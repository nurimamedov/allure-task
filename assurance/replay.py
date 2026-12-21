"""Compare archived test statuses to their original local Surefire and Allure files."""
from collections import Counter
import argparse
import fnmatch
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import results as runner


def _key(row):
    return row["module"], row["cls"], row["name"], str(row.get("idx"))


def check_context(meta, saved, problems):
    """Rebuild run invariants independently of the saved success flags."""
    if not isinstance(meta, dict):
        problems["missing_context"] += 1
        return
    source = meta.get("source")
    if (not isinstance(source, dict) or not all(source.get(k) for k in ("repository", "head", "fingerprint"))
            or meta.get("source_stable") is not True or source != meta.get("source_after")):
        problems["source_drift"] += 1
    if meta.get("config_restored") is not True:
        problems["config_not_restored"] += 1
    ips = meta.get("ips")
    if (not meta.get("host") or not isinstance(ips, list) or not ips or ips != meta.get("ips_after")
            or not all(isinstance(ip, str) and ip for ip in ips)):
        problems["stand_identity"] += 1
    verdict = meta.get("exit_code")
    if type(verdict) is not int or verdict != int(any(r.get("status") != "passed" for r in saved)):
        problems["exit_code"] += 1
    before, after, checks = (meta.get(k) for k in ("service_before", "service_after", "service_comparison"))
    if not all(isinstance(v, dict) for v in (before, after, checks)) or not set(before) == set(after) == set(checks):
        problems["runtime_coverage"] += 1
    else:
        for name, row in checks.items():
            expected = before[name]
            if (not isinstance(expected, dict) or not expected.get("version") or not expected.get("commit")
                    or expected != after[name] or not isinstance(row, dict) or row.get("status") != "stable"
                    or expected != row.get("before") or expected != row.get("after")
                    or row.get("missing") or row.get("drift")):
                problems["runtime_drift"] += 1


def check_plan(plan, rows, problems):
    """Every recorded selector must run and every recovered result must belong to the plan."""
    if not isinstance(plan, dict) or set(plan) != {r["module"] for r in rows}:
        problems["plan_modules"] += 1
        return
    for module, selectors in plan.items():
        if (not isinstance(selectors, list) or not selectors
                or not all(isinstance(s, str) and s.strip() for s in selectors)):
            problems["plan_format"] += 1
            continue
        patterns = []
        for selector in selectors:
            cls, sep, suffix = selector.partition("#")
            methods = suffix.split("+") if sep else ["*"]
            if not cls or any(not method or "#" in method for method in methods):
                problems["plan_format"] += 1
                continue
            patterns.extend((cls, method) for method in methods)
        results = [r for r in rows if r["module"] == module]
        missing = runner.selector_problems(selectors, results)
        if missing:
            problems["unexecuted_selector"] += len(missing)
        for row in results:
            if not any(row["cls"] == cls and fnmatch.fnmatchcase(row["name"], method)
                       for cls, method in patterns):
                problems["unexpected_result"] += 1


def replay(report, directory):
    problems = Counter()
    saved = report["rows"]
    check_context(report.get("meta"), saved, problems)
    rebuilt = []
    evidence = Path(directory).resolve() / "evidence"
    if not saved or evidence.is_symlink():
        raise ValueError("invalid archive")
    modules = {r["module"] for r in saved}
    if len({Path(m).name for m in modules}) != len(modules):
        raise ValueError("ambiguous modules")
    folders = {entry.name for entry in evidence.iterdir() if entry.is_dir()}
    if folders != {Path(m).name for m in modules}:
        problems["module_coverage"] += 1
    for module in sorted(modules):
        folder = (evidence / Path(module).name).resolve()
        if folder.parent != evidence or not folder.is_dir():
            raise ValueError("missing evidence directory")
        rebuilt.extend(runner.merge(runner.parse_surefire(folder, 0), runner.parse_allure(folder, 0), module))
    meta = report.get("meta")
    check_plan(meta.get("plan") if isinstance(meta, dict) else None, rebuilt, problems)
    by_key = {_key(r): r for r in rebuilt}
    if len(by_key) != len(rebuilt) or Counter(map(_key, saved)) != Counter(map(_key, rebuilt)):
        problems["identity"] += 1
    for row in saved:
        seen = by_key.get(_key(row))
        if not seen:
            continue
        for field in ("status", "display", "links", "ambiguous", "invalid", "disagree"):
            if row.get(field) != seen.get(field):
                problems[field] += 1
        if any(seen.get(k) for k in ("ambiguous", "invalid", "disagree")):
            problems["unresolved"] += 1
        if not seen.get("allure") or not seen.get("surefire"):
            problems["missing_adapter"] += 1
        paths = {Path(f).resolve() for f in row["evidence"]}
        if not {Path(f).resolve() for f in seen["evidence"]} <= paths:
            problems["evidence_identity"] += 1
        if any(not f.is_relative_to(evidence) or not f.is_file() for f in paths):
            problems["evidence_location"] += 1
    return dict(archive_consistent=not problems, counts=dict(Counter(r["status"] for r in rebuilt)),
                rows=len(rebuilt), problems=dict(sorted(problems.items())), external_authority=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        result = replay(json.loads(args.report.read_text()), args.report.parent)
    except (KeyError, OSError, TypeError, ValueError, AttributeError, RuntimeError):
        result = dict(archive_consistent=False, problems={"unreadable_archive": 1}, external_authority=False)
    print(json.dumps(result, sort_keys=True))
    return int(not result["archive_consistent"])


if __name__ == "__main__":
    sys.exit(main())
