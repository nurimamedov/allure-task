#!/usr/bin/env python3
"""Check a test diff against the expected results of the selected CASEs (task file or task.md).

For every CASE: distinctive tokens of its expected result (error codes, enum values, field names)
must occur in the final test sources; a CASE whose number and distinctive tokens are all absent is
reported as missing; values listed in order inside one JSON array of the expected response must be
asserted with containsExactly in that order. Text, not semantics: a hit is not proof the assertion
is right, a miss is a question to answer in the expectation matrix.

  expect_check.py --task TASK.json|task.md --repo WORKTREE --base origin/TARGET [--rev SHA] [--json]
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

STOP = {"HTTP", "JSON", "CASE", "GET", "POST", "PUT", "PATCH", "DELETE", "API", "URL", "UTC", "NULL",
        "TRUE", "FALSE", "ID", "UUID", "SQL", "AMQP", "OK", "NOT", "AND", "OR", "THE", "ERROR", "UPDATE", "REST", "MCP",
        "DB", "FS", "QA", "PK", "FK", "TODO"}
GENERIC = {"errorCode", "userMessage", "errorMessage", "createdAt", "updatedAt", "id", "isOneTime"}
UPPER_CAMEL = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b")
LOWER_CAMEL = re.compile(r"\b[a-z]+(?:[A-Z][a-z0-9]+)+\b")
ENUM = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")
CASE_HEAD = re.compile(r"^#{2,4}\s.*?CASE\s*(\d+(?:\.\d+)?)", re.I)
ORDER_PAIR = re.compile(r'"(\w+)"\s*:\s*"([A-Z][A-Z0-9_]{2,})"')


DATE_FORMAT = re.compile(r"\b[YMDHSTZ]{2,}(?:[-:.T][YMDHSTZ]{2,})*\b")
ORDER_WORDS = re.compile(r"сначала|затем|по\s+порядку|в\s+порядке|по\s+возрастанию|по\s+убыванию|отсортир|сортировк|order\s+by|sorted", re.I)


def clean(text):
    text = DATE_FORMAT.sub(" ", text)  # YYYY-MM-DDTHH:MM:SS is a format, not a term
    text = re.sub(r"\{[^{}\n]{1,60}\}", " ", text)  # placeholders like {orderProductAdd_id1}
    text = re.sub(r"https?://\S+", " ", text)
    # Quoted values and longer identifiers can be real expected terms.
    return re.sub(r"(?i)\b(?:as|see|like|как|см\.|аналогично|из|в)\s+CASE\s*\d+(?:\.\d+)*(?![\w\"'`]|\.\d)", " ", text)


def tokens(expected):
    t = clean(expected)
    out = {w for w in UPPER_CAMEL.findall(t)} | {w for w in LOWER_CAMEL.findall(t) if w not in GENERIC}
    out |= {w for w in ENUM.findall(t) if w not in STOP}
    return out


def ordered_values(expected):
    """Values of one key listed in order inside the expected JSON (e.g. INQUIRY then TECHORDER)."""
    by_key = {}
    for key, value in ORDER_PAIR.findall(expected):
        seq = by_key.setdefault(key, [])
        if value not in seq:
            seq.append(value)
    return {k: v for k, v in by_key.items() if len(v) >= 2}


def cases_from_md(text):
    out, cur = [], None
    for line in text.splitlines():
        m = CASE_HEAD.match(line)
        if m:
            cur = dict(case=m.group(1), title=line.strip("# ").strip(), body=[])
            out.append(cur)
        elif line.startswith("## "):
            cur = None
        elif cur is not None:
            cur["body"].append(line)
    for c in out:
        body = "\n".join(c.pop("body"))
        m = re.search(r"\*\*Ожидаем\w*\s+результат\w*:?\*\*:?(.*?)(?=\n\*\*Источник|\Z)", body, re.S | re.I)
        c["expected"] = m.group(1) if m else body
        c["selector"] = None
    return out


def cases_from_json(data):
    out = []
    for case in data.get("cases", []):
        for s in case.get("scenarios", []):
            num = re.match(r"(?i)^(?:CASE[ _]*)?(\d+(?:\.\d+)*)\b", s.get("case", ""))
            out.append(dict(case=num.group(1) if num else s.get("case", "?"), title=s.get("case", ""),
                            expected=s.get("expected", ""), selector=s.get("selector"), module=s.get("module")))
    return out


def load_cases(path):
    text = Path(path).read_text(encoding="utf-8")
    try:
        return cases_from_json(json.loads(text))
    except json.JSONDecodeError:
        return cases_from_md(text)


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def test_sources(repo, base, rev=None, cases=()):
    if rev:
        names = git(repo, "diff", "--name-only", base, rev).splitlines()
    else:
        names = git(repo, "diff", "--name-only", base).splitlines()
        names += git(repo, "ls-files", "--others", "--exclude-standard").splitlines()
    # A follow-up commit can change only one of several selected test classes.
    selected = {c["selector"].split("#")[0].split("$")[0].replace(".", "/")
                for c in cases if c.get("selector")}
    if selected:
        tree = git(repo, "ls-tree", "-r", "--name-only", rev) if rev else git(repo, "ls-files")
        names.extend(name for name in tree.splitlines()
                     if any(name.rsplit(".", 1)[0].endswith("/" + stem) for stem in selected))
    files = {}
    for name in dict.fromkeys(names):
        if not re.search(r"(^|/)src/test/.*\.(kt|java)$", name):
            continue
        try:
            files[name] = git(repo, "show", f"{rev}:{name}") if rev else (Path(repo) / name).read_text(encoding="utf-8")
        except (subprocess.CalledProcessError, OSError):
            pass
    return files


def case_present(num, code):
    n = re.escape(num)
    return bool(re.search(rf"(?i)case[\s_]*0?{n}\b(?!\.\d)|\"\s*{n}\s*\|", code))


def order_asserted(seq, code):
    """An exact, ordered comparison (containsExactly without InAnyOrder, or isEqualTo(listOf(...)))
    that mentions the values in the given order."""
    for m in re.finditer(r"containsExactly(?!InAnyOrder)\w*\s*\(|isEqualTo\(\s*(?:mutable)?listOf\(", code):
        window = code[m.start(): m.start() + 600]
        pos = [window.find(v) for v in seq]
        if all(p >= 0 for p in pos) and pos == sorted(pos):
            return True
    return False


def provider_terms(src, method, num):
    """Only a named, local Kotlin listOf provider and its uniquely labelled row."""
    binding = re.search(r'@MethodSource\(\s*"(\w+)"\s*\)', method)
    if not binding:
        return ""
    name = re.escape(binding[1])
    provider = re.search(rf"^([ \t]*)(?:private +)?fun +{name}\(\)\s*(?::[^=\n]+)?=\s*listOf\((.*?)^\1\)\s*$",
                         src, re.M | re.S)
    if not provider:
        return ""
    rows = re.finditer(r'^([ \t]*)\w+\(\s*testName\s*=\s*"([^"\n]+)"(.*?)^\1\),?[ \t]*$',
                       provider[2], re.M | re.S)
    matched = [row for row in rows if case_present(num, row[2])]
    if len(matched) != 1:
        return ""
    row = matched[0]
    # Restrict expansion to simple named arguments and unambiguous string lists.
    parts = [f"CASE_{num}", row[3]]
    indent = re.escape(provider[1])
    for ref in set(re.findall(r"=\s*(\w+)\s*,?[ \t]*$", row[3], re.M)):
        lists = re.findall(rf'^{indent}(?:private +)?val +{re.escape(ref)}\s*=\s*listOf\('
                           r'\s*"[^"\n]*"(?:\s*,\s*"[^"\n]*")*\s*,?\s*\)', src, re.M)
        if len(lists) == 1:
            parts.append(lists[0])
    return "\n".join(parts)


def conflict_code_values(repo, rev):
    """Read direct Kotlin enum string declarations from the selected source snapshot."""
    names = git(repo, "ls-tree", "-r", "--name-only", rev) if rev else git(repo, "ls-files", "--cached", "--others", "--exclude-standard")
    packages = {}
    for name in set(names.splitlines()):
        if Path(name).name != "ConflictCodes.kt" or (not rev and (Path(repo) / name).is_symlink()):
            continue
        try:
            src = git(repo, "show", f"{rev}:{name}") if rev else (Path(repo) / name).read_text(encoding="utf-8")
        except (subprocess.CalledProcessError, OSError):
            continue
        package = re.search(r"^package\s+([\w.]+)\s*$", src, re.M)
        declaration = re.search(r"enum class ConflictCodes\([^)]*\bval value:\s*String\s*\)\s*\{([^;}]*)", src, re.S)
        if package and declaration:
            key = package[1] + ".ConflictCodes"
            values = dict(re.findall(r'^\s*(\w+)\("([^"\\$\n]+)"\)\s*[,;]?\s*$', declaration[1], re.M))
            packages[key] = values if key not in packages else {}
    return packages


def resolve_conflict_codes(code, src, packages):
    """Expand only directly imported ConflictCodes references within the selected code."""
    imports = re.findall(r"^import\s+([\w.]+\.ConflictCodes)\s*$", src, re.M)
    if len(imports) != 1:
        return code
    values = packages.get(imports[0], {})
    return re.sub(r"\bConflictCodes\.(\w+)\.value\b",
                  lambda m: '"' + values[m[1]] + '"' if m[1] in values else m[0], code)


def selected_code(case, files, packages=None):
    packages = packages or {}
    selector = case.get("selector")
    if not selector:
        return "\n".join(resolve_conflict_codes(src, src, packages) for src in files.values())
    cls, _, method = selector.partition("#")
    module = case.get("module")
    selected = []
    for path, src in files.items():
        if module and not path.startswith(module + "/"):
            continue
        stem = cls.split("$")[0].replace(".", "/")
        if not ("/" + str(Path(path).with_suffix(""))).endswith("/" + stem):
            continue
        if not method:
            selected.append(resolve_conflict_codes(src, src, packages))
            continue
        # Scope the heuristic to the test and its annotations, not another test's provider.
        declaration = (r"(?:fun\s+|(?:public\s+|protected\s+|private\s+)?(?:static\s+)?void\s+)"
                       + re.escape(method) + r"\s*\(")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            match = re.match(r"^(\s*)(?:(?:public|private|internal|override|suspend)\s+)*" + declaration, line)
            if not match:
                continue
            indent = match[1]
            start = i
            while start and lines[start - 1].lstrip().startswith("@"):
                start -= 1
            end = i + 1
            if "}" not in line and not re.search(r"\)\s*=", line):
                while end < len(lines) and not re.match(re.escape(indent) + r"(?:}|@|fun\s)", lines[end]):
                    end += 1
            method_code = "\n".join(lines[start:end])
            selected.append(resolve_conflict_codes(method_code, src, packages))
            selected.append(resolve_conflict_codes(provider_terms(src, method_code, case["case"]), src, packages))
    return "\n".join(selected)


def check(cases, files, packages=None):
    findings = []
    for c in cases:
        code = selected_code(c, files, packages)
        if c.get("selector") and not code:
            findings.append(dict(case=c["case"], rule="E1-case-missing", severity="block",
                                 msg=f"selector not found in test sources: {c['selector']}"))
            continue
        toks = tokens(c["expected"])
        missing = sorted(t for t in toks if not re.search(r"\b" + re.escape(t) + r"\b", code))
        distinctive = {t for t in toks if UPPER_CAMEL.fullmatch(t) or ENUM.fullmatch(t)}
        if distinctive and distinctive <= set(missing) and not case_present(c["case"], code):
            findings.append(dict(case=c["case"], rule="E1-case-missing", severity="block",
                                 msg=f"no test or parameter row found; none of {sorted(distinctive)[:5]} in test sources"))
        elif missing:
            findings.append(dict(case=c["case"], rule="E2-token-missing", severity="hint",
                                 msg=f"expected-result terms not in test sources: {missing[:8]}"))
        if not ORDER_WORDS.search(c["expected"]):  # array order in an example is not a stated order (calibrated)
            continue
        for key, seq in ordered_values(c["expected"]).items():
            if all(v in code for v in seq) and not order_asserted(seq, code):
                findings.append(dict(case=c["case"], rule="E3-order", severity="warn",
                                     msg=f"{key}: {' → '.join(seq)} listed in order, no containsExactly in that order"))
    return findings


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--task", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--rev", help="read test sources at this commit instead of the worktree")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--all", action="store_true", help="also print hints (terms not found; noisy by design)")
    args = ap.parse_args()
    cases = load_cases(args.task)
    files = test_sources(args.repo, args.base, args.rev, cases)
    findings = check(cases, files, conflict_code_values(args.repo, args.rev))
    if args.json:
        print(json.dumps(dict(cases=len(cases), files=sorted(files), findings=findings), ensure_ascii=False, indent=1))
    else:
        print(f"{len(cases)} CASE, {len(files)} test files")
        for f in findings:
            if f["severity"] != "hint" or args.all:
                print(f"{f['severity']:5} {f['rule']:17} CASE {f['case']}: {f['msg']}")
        counts = {s: sum(1 for f in findings if f['severity'] == s) for s in ('block', 'warn', 'hint')}
        print(f"block={counts['block']} warn={counts['warn']} hint={counts['hint']}")
    return int(any(f["severity"] == "block" for f in findings))


if __name__ == "__main__":
    sys.exit(main())
