#!/usr/bin/env python3
"""Deterministic pre-MR lint of an autotest diff: allure-task rules plus recurring team review remarks.

Blocks only on rules calibrated against accepted MRs (low false-positive risk); everything else is a
warning or a hint for the reviewer pass in references/reviewer-checks.md. It never replaces reading
the Allure card / spec: expectation correctness is out of scope.

  review_lint.py --repo WORKTREE --base origin/release/2.4.0     # git diff BASE...HEAD
  review_lint.py --repo WORKTREE --base origin/TARGET --task TASK.json --counterexamples PAIRS.json
  review_lint.py --diff saved.diff [--json] [--counterexamples pairs.json]
"""
import argparse
from pathlib import Path
import json
import re
import subprocess
import sys

TEST_FILE = re.compile(r"(^|/)src/test/.*\.kt$|Test\.kt$")
ALLOWED_FUN_ANN = re.compile(r"@(Test|ParameterizedTest|RepeatedTest|TestFactory|BeforeAll|AfterAll|BeforeEach|AfterEach|JvmStatic)\b")
FUN = re.compile(r"^\s*(?:(?:private|internal|protected|public|override|suspend|inline)\s+)*fun\s+(?:<[^>]+>\s*)?([\w.`]+)\s*\(")
ASSERT = re.compile(r"\b(assertThat|assertEquals|assertTrue|assertFalse|assertNotNull|assertNull|assertAll|assertThrows)\s*\(")

RULES = [
    # id, severity, applies-to-test-files-only, pattern on added line, message
    ("R3-sql", "block", True, re.compile(r'"[^"]*\b(SELECT\s+.+\s+FROM|INSERT\s+INTO|DELETE\s+FROM|UPDATE\s+\w+\s+SET)\b', re.I),
     "raw SQL in a test; use DB request classes"),
    ("R3-http", "block", True, re.compile(r"\b(HttpClient|RestAssured|OkHttpClient|createStatement|JdbcTemplate)\b"),
     "raw HTTP/JDBC client in a test; use requesters"),
    ("R4-now", "warn", True, re.compile(r"\b(LocalDate(Time)?\.now\(|Instant\.now\(|System\.currentTimeMillis|SimpleDateFormat|\bDate\(\))"),
     "date from the agent clock; prefer the project's DB-clock date helpers (ok only for a request time window)"),
    ("R5-offer", "warn", True, re.compile(r"\b(productOffering\w*|offering\w*Id|offerId)\s*(=|to)\s*\d{5,}L?\b"),
     "literal offering id; take it from the project's offering constants (add it there with the fixture source if missing)"),
    ("R7-conflict-code", "warn", True,
     re.compile(r"^(?!\s*//).*\.allMatch\s*\{[^}]*\bin\s+(?:listOf|setOf)\s*\([^)]*\bConflictCodes\.\w+[^)]*,[^)]*\bConflictCodes\.\w+"),
     "Allowed codes alone can miss a swapped conflict. Check the required code and type for each entity ID."),
    ("T3-1sec", "warn", False, re.compile(r"\b(minus|plus)Seconds\(\s*1\s*\)"),
     "±1 s shift is flaky against DB clock; review asked for a larger margin"),
    ("T3-conv", "hint", False, re.compile(r"convertStringToSqlFormat\w*\(.*\)\.toRestFormatDate"),
     "date round-trip through string converters; the value is already in REST format"),
    ("T4-contains", "hint", True, re.compile(r"\.(containsAll|contains)\(|\.anySatisfy\b"),
     "loose collection check; if the spec fixes the set use containsExactly(InAnyOrder)/hasSize"),
    ("T5-astext-id", "block", True,  # warn was ignored in 1 of 2 replays; 0 hits on 5 merged MRs
     re.compile(r"""(?:path|get)\(\s*"\w*(?:Id|ID|_id)"\s*\)\??\.asText\(\)|\["\w*(?:Id|ID|_id)"\]\??\.asText\(\)|\b\w*(?:Id|ID)\w*\??\.asText\(\)"""),
     "id compared as text: \"123\" and 123 both pass; assert isIntegralNumber, then compare longValue() (asLong() also coerces strings)"),
    ("T5-id-text-fallback", "block", True,  # replay 22.11: lint for asText() was bypassed with this
     re.compile(r"""\b\w*(?:Id|ID|id)\w*\.textValue\(\)|isIntegralNumber[^\n]{0,80}\?:[^\n]{0,40}textValue\(\)"""),
     "id falls back to its text form, so a string id still passes; assert isIntegralNumber, then compare longValue()"),
    ("T12-companion", "hint", True, re.compile(r"^\s*companion\s+object\b"),
     "non-private companion object in a test; reviewers ask for private unless JUnit needs it"),
    ("T2-null-default", "hint", False, re.compile(r"\bval\s+\w+\s*:\s*[\w<>?, ]+\?\s*=\s*null\s*,?\s*$"),
     "`= null` default in a DTO field; reviewers asked to drop it"),
]


def parse_diff(text):
    """Yield dicts per file: path, new_file, added [(lineno, text)], removed [text], hunk_lines [(kind, text)]."""
    files, cur, new_no = [], None, 0
    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            cur = dict(path=None, new_file=False, added=[], removed=[], hunk=[])
            files.append(cur)
        elif raw.startswith("### "):  # GitLab API `changes[].diff` dumps: "### path" then hunks
            cur = dict(path=raw[4:].strip(), new_file=False, added=[], removed=[], hunk=[])
            files.append(cur)
        elif cur is None:
            continue
        elif raw.startswith("new file mode") or raw == "--- /dev/null":
            cur["new_file"] = True
        elif raw.startswith("+++ "):
            cur["path"] = None if raw[4:] == "/dev/null" else re.sub(r"^b/", "", raw[4:])
        elif raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            new_no = int(m.group(1)) if m else 0
            if raw.startswith("@@ -0,0 ") and not cur["hunk"]:
                cur["new_file"] = True
            cur["hunk"].append(("@", ""))
        elif raw.startswith("+") and not raw.startswith("+++"):
            cur["added"].append((new_no, raw[1:]))
            cur["hunk"].append(("+", raw[1:]))
            new_no += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            cur["removed"].append(raw[1:])
            cur["hunk"].append(("-", raw[1:]))
        elif raw.startswith(" "):
            cur["hunk"].append((" ", raw[1:]))
            new_no += 1
    return [f for f in files if f["path"]]


def annotation_block(hunk, idx):
    """Annotations above line idx (added or context) up to the previous statement end."""
    lines = []
    for kind, text in reversed(hunk[max(0, idx - 25):idx]):
        if kind in ("@", "-"):
            if kind == "@":
                break
            continue
        s = text.strip()
        if s.endswith("}") or s.endswith("{") or FUN.match(text) or s.startswith(("class ", "val ", "var ")):
            break
        lines.append(s)
    return " ".join(lines)


def lint(files):
    out = []
    for f in files:
        path, is_test = f["path"], bool(TEST_FILE.search(f["path"]))
        if re.search(r"(^|/)(TASK[^/]*|SPEC\.md|[A-Z_]*CHANGE_LOG[^/]*|task[^/]*\.json)$|(^|/)\.local/", path):
            out.append(dict(rule="R10-local", severity="block", path=path, line=None,
                            msg="task/SPEC/change-log/local file must stay out of product commits"))
        if is_test and f["new_file"] and path.endswith("Test.kt"):
            body = "\n".join(t for _, t in f["added"])
            for ann in ("@AllureLink(", "@DisplayName("):
                if ann not in body:
                    out.append(dict(rule="R2-annotations", severity="block", path=path, line=None,
                                    msg=f"new test class without {ann[:-1]}"))
        if is_test:
            n = 0
            for i, (kind, text) in enumerate(f["hunk"]):
                if kind == "+":
                    lineno = f["added"][n][0]
                    n += 1
                    m = FUN.match(text)
                    if m and not ALLOWED_FUN_ANN.search(annotation_block(f["hunk"], i)):
                        out.append(dict(rule="R1-helper", severity="block", path=path, line=lineno,
                                        msg=f"new non-test function `{m.group(1)}` inside a test file; use/extend shared utilities"))
            removed = sum(1 for t in f["removed"] if ASSERT.search(t))
            added = sum(1 for _, t in f["added"] if ASSERT.search(t))
            if removed > added:
                out.append(dict(rule="R7-weaker", severity="warn", path=path, line=None,
                                msg=f"assertions removed {removed} > added {added}; confirm no scenario was weakened"))
            if any(re.search(r"@Disabled\b|assumeTrue\(|assumeFalse\(", t) for _, t in f["added"]):
                out.append(dict(rule="R7-disabled", severity="warn", path=path, line=None,
                                msg="test disabled/assumed away; needs a bug link and the user's agreement"))
        for lineno, text in f["added"]:
            for rid, sev, tests_only, rx, msg in RULES:
                if (not tests_only or is_test) and rx.search(text):
                    out.append(dict(rule=rid, severity=sev, path=path, line=lineno, msg=msg))
            s = text.strip()
            if s.startswith("//") and "http" not in s:
                code_like = re.search(r"[;{}]|\w\(.*\)|\s=\s", s[2:])
                if code_like:
                    if not re.search(r"\b[A-Z][A-Z0-9]+-\d+\b", s):
                        out.append(dict(rule="T2-commented-code", severity="warn", path=path, line=lineno,
                                        msg="commented-out code; delete it or link the bug it documents"))
                elif is_test and not re.search(r"[А-Яа-яЁё]", s) and len(re.findall(r"[A-Za-z]{2,}", s)) >= 2:
                    out.append(dict(rule="R8-comment-lang", severity="warn", path=path, line=lineno,
                                    msg="English comment in a test; this team writes brief Russian comments (drop the rule elsewhere)"))
            if text != text.rstrip():
                out.append(dict(rule="T2-whitespace", severity="warn", path=path, line=lineno, msg="trailing whitespace"))
    return out


def counterexample_findings(files, pairs):
    """Check review records, not the Kotlin assertions themselves."""
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("expected a non-empty array of counterexamples")
    paths = {f["path"] for f in files if TEST_FILE.search(f["path"])}
    findings = []
    for i, pair in enumerate(pairs, 1):
        if not isinstance(pair, dict) or not all(isinstance(pair.get(k), str) and pair[k].strip()
                                                for k in ("path", "case", "evidence")):
            raise ValueError(f"pair {i}: require path, case and evidence")
        path = pair["path"]
        if path not in paths or not {"control", "invalid"} <= pair.keys():
            raise ValueError(f"pair {i}: require a test path in the diff and both JSON samples")
        # Python treats False and 0 as equal. JSON types matter, object key order does not.
        if json.dumps(pair["control"], sort_keys=True) == json.dumps(pair["invalid"], sort_keys=True):
            raise ValueError(f"pair {i}: control and invalid sample are identical")
        if pair.get("control_passed") is not True or pair.get("invalid_passed") is not False:
            findings.append(dict(rule="R7-counterexample", severity="block", path=path, line=None,
                                 msg=f"{pair['case']} (pair {i}): need a passing control and rejected invalid sample"))
    return findings


def matrix_findings(task, pairs, sha):
    """Match each selected scenario and assertion to the reviewed commit."""
    selected = set()
    for card in task["cases"]:
        for sc in card.get("scenarios", []):
            label = str(sc.get("case") or sc.get("selector") or "").strip()
            key = f"{card['id']}/{label}"
            if "parameter" in sc:
                key += f"[{sc['parameter']}]"
            if sc.get("review_id"):
                key = str(sc["review_id"])
            if not label or key in selected:
                raise ValueError(f"missing or duplicate scenario {key}, use unique review_id for variants")
            selected.add(key)
    matrix = task.get("expectation_matrix")
    if not selected or not isinstance(matrix, list) or not matrix:
        raise ValueError("require selected scenarios and a non-empty expectation_matrix")

    def identity(row):
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in ("case", "path", "assertion")):
            raise ValueError("each row and pair needs case, path and assertion")
        return row["case"], row["path"], row["assertion"]

    supplied = set()
    for pair in pairs:
        key = identity(pair)
        if pair.get("sha") != sha:
            raise ValueError(f"{key[0]}: pair must cite reviewed HEAD {sha}")
        supplied.add(key)

    findings, required, seen, covered = [], set(), set(), set()
    for row in matrix:
        key = identity(row)
        case, path, assertion = key
        if case not in selected or key in seen:
            raise ValueError(f"unknown scenario or duplicate assertion: {case} {assertion}")
        seen.add(key)
        covered.add(case)
        strength, detection = row.get("strength"), row.get("detection")
        if strength not in ("exact", "partial", "missing") or detection not in ("proven", "limited", "unverified"):
            raise ValueError(f"{case}: invalid strength or detection")
        if not isinstance(row.get("expected"), str) or not row["expected"].strip():
            raise ValueError(f"{case}: missing expected result")
        reason = row.get("reason")
        if strength != "exact" or detection != "proven":
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(f"{case}: record the unresolved expectation or fixture limit")
            findings.append(dict(rule="R7-coverage", severity="warn" if detection == "limited" and strength == "exact" else "block",
                                 path=path, line=None, msg=f"{case} {assertion}: {strength}, {detection}: {reason}"))
        if strength != "missing" and detection != "unverified":
            required.add(key)
    for case in sorted(selected - covered):
        findings.append(dict(rule="R7-coverage", severity="block", path="", line=None,
                             msg=f"{case}: missing expectation matrix row"))
    for case, path, assertion in sorted(required - supplied):
        findings.append(dict(rule="R7-counterexample", severity="block", path=path, line=None,
                             msg=f"{case} {assertion}: missing control and invalid sample"))
    if supplied - seen:
        raise ValueError("counterexample outside the selected assertion matrix")
    return findings


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--diff", help="unified diff file")
    src.add_argument("--repo", help="worktree; compares --base...HEAD")
    ap.add_argument("--base", help="base ref for --repo, e.g. origin/release/1.20.0")
    ap.add_argument("--task", help="Final review of a committed diff against the selected assertion matrix")
    ap.add_argument("--counterexamples", help="reviewed control/invalid JSON pairs, see reviewer-checks.md")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.task and not (args.repo and args.counterexamples):
        ap.error("--task requires --repo, --base and --counterexamples")
    if args.repo:
        if not args.base:
            ap.error("--repo needs --base")
        text = subprocess.run(["git", "-C", args.repo, "diff", "--no-color", "-M", f"{args.base}...HEAD"],
                              capture_output=True, text=True, check=True).stdout
    else:
        with open(args.diff, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    files = parse_diff(text)
    findings = lint(files)
    if args.counterexamples:
        try:
            with open(args.counterexamples, encoding="utf-8") as fh:
                pairs = json.load(fh)
            findings.extend(counterexample_findings(files, pairs))
            if args.task:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                from task import check_sources
                task = json.loads(Path(args.task).read_text(encoding="utf-8"))
                if Path(task["repository"]).resolve() != Path(args.repo).resolve():
                    raise ValueError("task belongs to a different checkout")
                target = task.get("mr", {}).get("target_branch")
                if target and args.base != "origin/" + target:
                    raise ValueError("base must match the recorded MR target")
                problems = check_sources(task)["problems"]
                if problems:
                    raise ValueError(", ".join(problems))
                git = ["git", "-C", args.repo]
                if subprocess.check_output(git + ["status", "--porcelain"]):
                    raise ValueError("commit the reviewed changes locally before final review")
                sha = subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip()
                findings.extend(matrix_findings(task, pairs, sha))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as exc:
            ap.error(f"--counterexamples: {exc}")
    order = {"block": 0, "warn": 1, "hint": 2}
    findings.sort(key=lambda x: (order[x["severity"]], x["path"], x["line"] or 0))
    if args.json:
        print(json.dumps(findings, ensure_ascii=False, indent=1))
    else:
        for x in findings:
            loc = f"{x['path']}:{x['line']}" if x["line"] else x["path"]
            print(f"{x['severity']:5} {x['rule']:18} {loc}  {x['msg']}")
        counts = {s: sum(1 for x in findings if x["severity"] == s) for s in order}
        print(f"block={counts['block']} warn={counts['warn']} hint={counts['hint']}")
        if not args.task:
            print("Matrix unchecked. For final review add --task TASK.json --counterexamples PAIRS.json.")
    return int(any(x["severity"] == "block" for x in findings))


if __name__ == "__main__":
    raise SystemExit(main())
