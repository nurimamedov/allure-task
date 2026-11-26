#!/usr/bin/env python3
"""Prepare local Allure task context; verify run source and selected-scenario coverage."""
import argparse
from collections import Counter
import datetime as dt
import json
from pathlib import Path
import re
import subprocess
import sys

import os

sys.path.insert(0, str(Path(__file__).resolve().parent))
from allure_source import allure_lookup
from source_snapshot import snapshot


def case_url(case):
    """Card link when ALLURE_URL and ALLURE_PROJECT_ID are set, else empty."""
    base, project = os.environ.get("ALLURE_URL", "").rstrip("/"), os.environ.get("ALLURE_PROJECT_ID", "")
    return f"{base}/project/{project}/test-cases/{case}" if base and project else ""


def init_task(repo, cases, target, output):
    source = snapshot(repo)
    requested = Path(output).expanduser()
    if requested.is_symlink():
        raise ValueError("Task output must not be an existing symlink")
    root, dest = Path(source["repository"]), requested.resolve()
    if dest.is_relative_to(root):
        ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--", str(dest)],
                                 capture_output=True).returncode == 0
        if not ignored:
            raise ValueError("Task file must be outside the product repo or in a Git-ignored directory")
    if dest.exists():
        raise ValueError("Task file already exists; reuse it without overwriting evidence")
    for case in cases:
        if not re.fullmatch(r"[1-9]\d*", case):
            raise ValueError("Pass resolved numeric case IDs, not launch/result URLs")
    data = {
        "schema": 1, "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "repository": str(root), "source_at_start": source, "target": target,
        "function": {"code": "", "name": ""}, "sources": [], "style_examples": [],
        "cases": [{"id": int(case),
                   "url": case_url(case),
                   "matches": [{"module": mod, "selector": selector}
                               for mod, selector in allure_lookup(str(root), case)],
                   "scenarios": []} for case in dict.fromkeys(cases)],
        "excluded": [], "stand": {"host": ""}, "runs": [],
        "jira": {"searches": [], "candidates": [], "fields": {}},
        "mr": {}, "authorization": [],
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return {"task": str(dest), "source": source,
            "cases": [{"id": c["id"], "matches": c["matches"]} for c in data["cases"]],
            "next": "Fill complete selected scenarios, requirements, style examples and stand evidence"}


REQUIREMENT_KINDS = ("confluence", "openapi", "yaml", "business", "functional", "spec", "jira")


def _source_ids(value):
    if isinstance(value, list):
        return [str(v) for v in value]
    return re.findall(r"[\w.\-]+", str(value or ""))


def _versioned(src):
    kind = str(src.get("kind", "")).lower()
    if "allure" in kind:
        return bool(src.get("snapshot") or src.get("evidence") or src.get("artifact") or src.get("changeId")
                    or src.get("change_id") or src.get("revision")
                    or src.get("result_id") or src.get("launch_id") or src.get("resultId") or src.get("launchId"))
    if "analyst" in kind or "user" in kind:  # a dated reply: the id or a date field pins it
        return bool(src.get("date") or re.search(r"20\d{6}|20\d{2}-\d{2}-\d{2}", str(src.get("id", ""))))
    if "openapi" in kind or "yaml" in kind:
        sha = src.get("sha") or (src.get("revision") if re.fullmatch(r"[0-9a-f]{7,40}", str(src.get("revision", ""))) else None)
        return bool(sha and (src.get("ref") or src.get("path") or src.get("paths")))
    if "jira" in kind:
        return bool(src.get("url") or src.get("key"))
    if "gitlab" in kind or "code" in kind:
        return bool(src.get("sha") or src.get("ref"))
    return bool(src.get("revision") or src.get("version") or src.get("pageVersion") or src.get("page_version")
                or src.get("sha"))


def check_sources(task):
    """Before the first test edit: every selected CASE has an expectation tied to versioned sources,
    at least one requirement beyond the Allure card (or a recorded reason), and no open conflict."""
    problems = []
    sources = {s.get("id"): s for s in task.get("sources", []) if isinstance(s, dict)}
    for sid, src in sources.items():
        if not _versioned(src):
            problems.append(f"source {sid}: no version marker (spec page revision, YAML sha+ref, Allure snapshot/changeId)")
    for case in task.get("cases", []):
        for sc in case.get("scenarios", []):
            label = f"{case.get('id')} {sc.get('case') or sc.get('selector') or '?'}"
            if not str(sc.get("expected") or sc.get("steps") or "").strip():
                problems.append(f"{label}: expected result not recorded")
            ids = _source_ids(sc.get("sources"))
            if not ids:
                problems.append(f"{label}: no sources")
                continue
            unknown = [i for i in ids if i not in sources]
            if unknown:
                problems.append(f"{label}: unknown source ids {unknown}")
            kinds = [str(sources[i].get("kind", "")).lower() for i in ids if i in sources]
            if not any(any(k in kind for k in REQUIREMENT_KINDS) for kind in kinds) and not sc.get("requirement_check"):
                problems.append(f"{label}: only the Allure card; add the functional spec, API contract or business requirement, or record requirement_check with the reason")
    for conflict in task.get("conflicts", []) or []:
        if not (isinstance(conflict, dict) and conflict.get("verdict") and conflict.get("basis")):
            problems.append(f"conflict {(conflict.get('id') or conflict.get('case') or '?') if isinstance(conflict, dict) else conflict}: "
                            "record verdict and basis (applicability, later requirement change, rank) before editing")
    return {"ready": not problems, "problems": problems}


def verify_run(task, report):
    if not isinstance(task, dict) or type(task.get("schema")) is not int or task["schema"] != 1:
        raise ValueError("Unsupported or missing task schema")
    if not isinstance(report, dict):
        raise ValueError("Report must be a JSON object")
    meta, rows = report.get("meta", {}), report.get("rows", [])
    cases, stand = task.get("cases", []), task.get("stand", {})
    if not isinstance(meta, dict) or not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ValueError("Report must contain meta object and rows array of objects")
    if not isinstance(stand, dict) or not isinstance(stand.get("host", ""), str):
        raise ValueError("Task stand must contain a host string")
    if not isinstance(cases, list) or any(not isinstance(c, dict) for c in cases):
        raise ValueError("Task cases must be an array of objects")
    for case in cases:
        selected = case.get("scenarios", [])
        if not isinstance(selected, list) or any(
                not isinstance(s, dict) or not isinstance(s.get("selector", ""), str) for s in selected):
            raise ValueError("Case scenarios must be objects with selector strings")
    current = snapshot(task["repository"])
    problems = []
    for name in ("source", "source_after"):
        observed = meta.get(name)
        if not isinstance(observed, dict) or any(observed.get(k) != current[k]
                               for k in ("repository", "head", "fingerprint")):
            problems.append(f"{name}: report does not prove the current source snapshot")
    expected_host = stand.get("host", "")
    if not expected_host or expected_host.lower() != str(meta.get("host", "")).lower():
        problems.append("stand: selected host is missing or differs from the run")
    comparison = meta.get("service_comparison") if isinstance(meta.get("service_comparison"), dict) else {}
    for name, expected in (stand.get("expected_services") or {}).items():
        data = comparison.get(name)
        if not data:
            problems.append(f"runtime {name}: not recorded; rerun with --runtime-service {name}")
            continue
        for side in ("before", "after"):
            seen = (data.get(side) or {})
            for key in ("commit", "version"):
                want = (expected or {}).get(key)
                got = seen.get(key)
                if want and not (got and (str(got).startswith(str(want)) or str(want).startswith(str(got)))):
                    problems.append(f"runtime {name}: {side} {key} {got or 'unknown'} is not the expected {want}")
    if not rows:
        problems.append("run: no results")
    verdict = meta.get("exit_code")
    if type(verdict) is not int or verdict not in (0, 1):
        problems.append("run: incomplete run or missing runner verdict")
    elif bool(verdict) != any(r.get("status") != "passed" for r in rows):
        problems.append("run: verdict contradicts result rows")
    if any(r.get("disagree") for r in rows):
        problems.append("run: Surefire and Allure disagree; inspect both artifacts")
    if any(r.get("invalid") or r.get("ambiguous")
           or r.get("status") not in ("passed", "failed", "broken", "skipped") for r in rows):
        problems.append("run: invalid or ambiguous result artifacts")
    identities = [(r.get("module"), r.get("cls"), r.get("name"), str(r.get("idx"))) for r in rows]
    if len(set(identities)) != len(identities):
        problems.append("run: duplicate result identity")
    for row in rows:
        evidence = row.get("evidence")
        if not isinstance(evidence, list) or not evidence or any(
                not isinstance(path, str) or not Path(path).is_file() for path in evidence):
            problems.append("run: missing or invalid saved evidence")
    scenarios = []
    for case in cases:
        selected = case.get("scenarios", [])
        if not selected:
            problems.append(f"case {case.get('id')}: selected scenarios are not recorded")
        scenarios.extend((case.get("id"), item) for item in selected)
    if not scenarios:
        problems.append("task: no selected scenarios")
    scenario_results = []
    for case_id, scenario in scenarios:
        selector = scenario.get("selector", "")
        module = scenario.get("module", "")
        cls, _, method = selector.partition("#")
        if not isinstance(module, str) or not module:
            problems.append(f"{selector}: record the test module")
        if not cls or not method:
            problems.append(f"{selector or '(missing selector)'}: record FQN#method for each selected CASE")
        if "parameter" in scenario and not re.fullmatch(r"[1-9]\d*", str(scenario["parameter"])):
            problems.append(f"{selector}: parameter must be an explicit positive result index")
        matched = [r for r in rows if module and r.get("module") == module and cls and r.get("cls") == cls
                   and method and r.get("name") == method
                   and ("parameter" not in scenario or str(r.get("idx")) == str(scenario["parameter"]))]
        label = scenario.get("case") or selector or "(missing selector)"
        results = []
        for row in matched:
            paths = row.get("evidence", [])
            paths = paths if isinstance(paths, list) else []
            artifacts = {"results": [], "attachments": [], "other": []}
            for path in paths:
                if not isinstance(path, str):
                    continue
                name = Path(path).name
                if name.startswith("TEST-") and name.endswith(".xml") or name.endswith("-result.json"):
                    artifacts["results"].append(path)
                elif name.endswith("-attachment") or "-attachment." in name:
                    artifacts["attachments"].append(path)
                else:
                    artifacts["other"].append(path)
            results.append({"outcome": row.get("status"), "parameter": row.get("idx"),
                            "artifacts": artifacts, "observations": row.get("observations", []),
                            "ambiguous": bool(row.get("ambiguous") or row.get("disagree")
                                              or row.get("invalid"))})
        scenario_results.append({"allure_case_id": case_id, "case": label, "selector": selector,
                                 "module": module, "parameter": scenario.get("parameter"),
                                 "stand": meta.get("host"), "results": results,
                                 "runtime": meta.get("service_comparison", "not recorded")})
        if not matched or any(r.get("status") not in ("passed", "failed", "broken") for r in matched):
            problems.append(f"{label}: selected scenario was not fully executed")
        if method and "parameter" not in scenario and (
                any(r.get("idx") is not None for r in matched)
                or sum(s.get("selector") == selector and s.get("module") == module
                       for _, s in scenarios) > 1):
            problems.append(f"{label}: record parameter indices to prove each CASE mapping")
    counts = dict(Counter(r.get("status", "unknown") for r in rows))
    return {"evidence_consistent": not problems, "all_passed": not problems and bool(rows) and all(
        r.get("status") == "passed" for r in rows), "counts": counts, "problems": problems,
        "source": current, "scenarios": scenario_results,
        "note": "Artifacts are not proof of message content; inspect observations and attachments"}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    commands = ap.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create task context without network calls or overwriting")
    init.add_argument("--repo", required=True)
    init.add_argument("--case", action="append", required=True, dest="cases")
    init.add_argument("--target", action="append", default=[], metavar="PRODUCT=VERSION",
                      help="Target version of each product under test, e.g. --target billing=2.4.0")
    init.add_argument("--out", required=True)
    snap = commands.add_parser("snapshot", help="Print current source identity without raw content")
    snap.add_argument("--repo", required=True)
    sources = commands.add_parser("check-sources", help="Before the first edit: versioned requirement sources per CASE")
    sources.add_argument("task")
    verify = commands.add_parser("verify-run", help="Check source identity and scenario coverage")
    verify.add_argument("task")
    verify.add_argument("report")
    args = ap.parse_args()
    try:
        if args.command == "init":
            pairs = [item.partition("=") for item in args.target]
            target = {name.strip(): version.strip() for name, _, version in pairs}
            if not target or any(not name or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version)
                                 for name, version in target.items()):
                raise ValueError("Supply at least one explicit target version, e.g. --target billing=2.4.0")
            result = init_task(args.repo, args.cases, target, args.out)
        elif args.command == "snapshot":
            result = snapshot(args.repo)
        elif args.command == "check-sources":
            with open(args.task, encoding="utf-8") as stream:
                result = check_sources(json.load(stream))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ready"] else 1
        else:
            with open(args.task, encoding="utf-8") as stream:
                task = json.load(stream)
            with open(args.report, encoding="utf-8") as stream:
                report = json.load(stream)
            result = verify_run(task, report)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("evidence_consistent") is False else 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        # Do not echo command stderr: a configured Git transport may contain credentials.
        print(json.dumps({"error": str(error) if not isinstance(error, subprocess.CalledProcessError)
                          else "Git source inspection failed"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
