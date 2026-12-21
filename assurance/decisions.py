"""Pure evidence checks, shared by local CLI and read-only MCP. No authority to write."""

from collections import Counter
import hashlib
import json
import math
import re


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def freeze(plan):
    data = dict(plan)
    for field in ("sources", "scope", "causes", "checks"):
        data[field] = sorted(plan[field], key=canonical)
    data["scope"] = [
        dict(c, sources=sorted(c["sources"]), required=sorted(c["required"])) for c in data["scope"]
    ]
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def text(value):
    return isinstance(value, str) and value.strip().casefold() not in (
        "",
        "unknown",
        "tbd",
        "todo",
        "не решено",
        "?",
    )


def number(x):
    return type(x) in (int, float) and math.isfinite(x) and x > 0


def _signal(value):
    # Equality of wire values must distinguish true, 1, "1", and explicit null.
    if value is not None and type(value) not in (str, bool, int, float):
        raise ValueError("a prediction must be a scalar")
    return canonical(value)


def investigate(plan, observed):
    """Filter deterministic predictions and rank unobserved probes. Never assign a cause."""
    causes = plan["causes"]
    if (not isinstance(causes, list) or len(causes) < 2 or not all(map(text, causes))
            or len(set(causes)) != len(causes)):
        raise ValueError("expected distinct causes")
    checks = _indexed(plan["checks"])
    if not isinstance(observed, dict) or not observed.keys() <= checks.keys():
        raise ValueError("unexpected observation")
    remaining = set(causes)
    excluded = {}
    for key, check in checks.items():
        preds = check["outcomes"]
        if not number(check["cost"]) or not isinstance(preds, dict) or preds.keys() != set(causes):
            raise ValueError("invalid cost or incomplete outcomes")
        for cause, prediction in preds.items():
            signal = _signal(prediction)
            if key in observed and signal != _signal(observed[key]):
                remaining.discard(cause)
                excluded.setdefault(cause, []).append(key)
    options = []
    n = len(remaining)
    for key in sorted(checks.keys() - observed.keys()):
        check = checks[key]
        groups = Counter(_signal(check["outcomes"][c]) for c in remaining)
        if len(groups) < 2:
            continue
        # Equal design weights, deterministic outcomes. No probability of a product bug.
        bits = math.fsum(-(k/n) * math.log2(k/n) for k in groups.values())
        cost = check["cost"]
        score = bits / cost
        if not math.isfinite(score):
            raise ValueError("invalid information per cost")
        pairs = (n*n - sum(k*k for k in groups.values())) // 2
        options.append(dict(id=key, cost=cost, distinguished_pairs=pairs,
                            bits=bits, bits_per_cost=score))
    choice = min(options, key=lambda r: (-r["bits_per_cost"], r["cost"], r["id"]), default=None)
    state = ("revise_hypotheses" if not n else "one_compatible" if n == 1 else
             "discriminate" if choice else "indistinguishable")
    return dict(state=state, remaining=sorted(remaining), observed=sorted(observed),
                refuted_by={c: sorted(v) for c, v in sorted(excluded.items())}, next_check=choice)


def next_check(plan):
    return investigate(plan, {})["next_check"]


def _validate_inquiry(plan, cases):
    """A planned measurement is either bound to one tracked field or a future proposal."""
    if "inquiry" not in plan:
        if any("observe" in check for check in plan["checks"]):
            raise ValueError("measurement without inquiry")
        return
    inquiry = plan["inquiry"]
    if (set(inquiry) != {"claim", "kind", "source", "compatible"} or not text(inquiry["claim"])
            or inquiry["kind"] not in ("rule", "regression", "hypothesis")
            or not text(inquiry["source"])):
        raise ValueError("invalid inquiry")
    allowed = inquiry["compatible"]
    if (not isinstance(allowed, list) or not allowed or len(allowed) != len(set(allowed))
            or not set(allowed) < set(plan["causes"])):
        raise ValueError("identify conforming and contrary predictions")
    seen, matches = set(), set(plan["causes"])
    for check in plan["checks"]:
        if "observe" not in check:
            if not text(check.get("procedure")):
                raise ValueError("proposed experiment has no procedure")
            continue
        binding = check["observe"]
        if not isinstance(binding, dict) or set(binding) != {"case", "field"}:
            raise ValueError("invalid measurement binding")
        key, field = binding["case"], binding["field"]
        case = cases[key]
        if ((key, field) in seen or field not in case["expected"]
                or inquiry["source"] not in case["sources"]):
            raise ValueError("duplicate or ungrounded measurement")
        expected = _signal(case["expected"][field])
        matches.intersection_update(c for c, v in check["outcomes"].items() if _signal(v) == expected)
        seen.add((key, field))
    if not seen or matches != set(allowed):
        raise ValueError("linked measurements must distinguish compliance from violations")


def editorial(original, edited):
    pattern = r"https?://[^\s)]+|\b[A-Z][A-Z0-9]+-\d+|\d+(?:[.,]\d+)*%?|\b(?:не|нет|возможно|предположительно|вероятно|гипотеза|неизвестно|unknown|may|might)\b"

    def facts(s):
        return Counter(re.findall(pattern, s.casefold()))

    return bool(edited.strip()) and facts(original) == facts(edited)


def _indexed(rows):
    if not isinstance(rows, list) or any(not text(r["id"]) for r in rows):
        raise ValueError("invalid ids")
    result = {r["id"]: r for r in rows}
    if not result or len(result) != len(rows):
        raise ValueError("missing or duplicate ids")
    return result


ROLE = re.compile(r"(?<![\w:])OAPI:v\d+(?::[\w.-]+)+", re.I)
TRANSPORT = {"path", "method", "roles", "origin", "role_origin"}


def role_names(precondition):
    if not isinstance(precondition, str):
        raise ValueError("invalid precondition")
    return sorted({m.rstrip(".") for m in ROLE.findall(precondition)})


def _roles(value):
    return isinstance(value, list) and all(map(text, value)) and len(set(value)) == len(value)


def _plan_problems(plan):
    refs = _indexed(plan["sources"])
    cases = _indexed(plan["scope"])
    _validate_inquiry(plan, cases)
    issues = set()
    if not text(plan.get("sha")) or not next_check(plan):
        issues.add("missing_runtime_or_experiment")
    for key, case in cases.items():
        expected, required = case["expected"], case["required"]
        if (not isinstance(expected, dict) or not expected or "expectation" in expected
                or set(expected) == {"outcome"} or not text(case["contrary"])
                or not isinstance(required, list) or not all(map(text, required))
                or len(set(required)) != len(required) or not expected.keys() <= set(required)
                or not all(map(text, expected))):
            issues.add("invalid_prediction:" + key)
            continue
        ids = case["sources"]
        if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
            issues.add("invalid_sources:" + key)
            continue
        for sid in ids:
            ref = refs[sid]
            if (not all(text(ref.get(f)) for f in ("origin", "revision", "clause"))
                    or ref.get("complete") is not True or ref.get("applicable") is not True
                    or any(ref.get(f) for f in ("ambiguous", "obsolete", "archived", "truncated", "tiedPageIds"))):
                issues.add("source:" + sid)
        roles = role_names(case.get("precondition", ""))
        if ("roles" in expected and not _roles(expected["roles"])) or (
                roles and sorted(expected.get("roles", [])) != roles):
            issues.add("role_scope:" + key)
        if (roles or "roles" in expected or "method" in expected or case.get("transport") == "http") and (
                not isinstance(expected.get("path"), str) or not expected["path"].startswith("/")
                or any(c in expected["path"] for c in "?# ")
                or type(expected.get("http")) is not int or not 100 <= expected["http"] <= 599):
            issues.add("route_scope:" + key)
        if "roles" in expected and case.get("role_scope") not in ("setup", "effective"):
            issues.add("role_scope:" + key)
        if case.get("transport") == "http" and not text(expected.get("origin")):
            issues.add("origin_scope:" + key)
        if case.get("transport") == "http" and "roles" in expected and (
                not text(expected.get("role_origin"))):
            issues.add("role_binding:" + key)
        if case.get("transport") == "http" and expected.get("method") not in (
                "GET", "POST", "PATCH", "DELETE", "PUT", "HEAD", "OPTIONS"):
            issues.add("method_scope:" + key)
    return sorted(issues)


def preflight(plan):
    try:
        issues = _plan_problems(plan)
        return dict(ready=not issues, problems=issues, frozen=None if issues else freeze(plan),
                    next_check=None if issues else next_check(plan))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        return dict(ready=False, problems=["invalid_or_missing_plan"], frozen=None)


def _assess(packet):
    plan = packet["plan"]
    reasons = set(_plan_problems(plan))
    failures = set()
    if packet["frozen"] != freeze(plan):
        reasons.add("forecast_changed")
    sources = _indexed(plan["sources"])
    cases = _indexed(plan["scope"])
    rows = _indexed(packet["rows"])
    recommendation = next_check(plan)
    if not recommendation:
        reasons.add("no_discriminating_check")
    if not text(plan["sha"]) or packet.get("before") != plan["sha"] or packet.get("after") != plan["sha"]:
        reasons.add("runtime_unknown_or_changed")
    if rows.keys() != cases.keys():
        reasons.add("scope_changed")
    origins = set()
    for key, case in cases.items():
        origins.update(sources[sid]["origin"] for sid in case["sources"])
        if key not in rows:
            continue
        row = rows[key]
        expected = case["expected"]
        actual = row["actual"]
        if not isinstance(expected, dict) or not expected or not isinstance(actual, dict):
            raise ValueError("invalid outcome")
        # A newly observed role or route cannot silently fall outside the frozen checks.
        for field in TRANSPORT:
            if field in row or (field in actual and field not in expected):
                reasons.add("unplanned_" + field + ":" + key)
        if "roles" in actual and _roles(actual["roles"]) and _roles(expected.get("roles")):
            actual = dict(actual, roles=sorted(actual["roles"]))
            expected = dict(expected, roles=sorted(expected["roles"]))
        if case.get("role_scope") == "effective" and row.get("effective_roles_verified") is not True:
            reasons.add("unverified_effective_roles:" + key)
        if row.get("reused_exchange"):
            reasons.add("reused_http_exchange:" + key)
        if row.get("duplicate_request"):
            reasons.add("duplicate_request:" + key)
        if not expected.keys() <= actual.keys():
            reason = "missing_response"
            if case.get("transport") == "http":
                if not actual:
                    reason = "missing_http_evidence"
                elif row.get("missing_element"):
                    reason = "missing_array_element"
                else:
                    reason = "missing_http_field"
            reasons.add(reason + ":" + key)
        if any(k in actual and canonical(actual[k]) != canonical(v) for k, v in expected.items()):
            failures.add("response:" + key)
        required = set(case["required"])
        if not expected.keys() <= required:
            reasons.add("untracked_expectation:" + key)
        for field in required - expected.keys():
            if field == "events":
                e = row.get(field, {})
                if (
                    not number(e.get("window"))
                    or not number(e.get("observed"))
                    or e["observed"] < e["window"]
                    or not text(e.get("correlation"))
                    or e.get("control") is not True
                    or type(e.get("matched")) is not int
                    or e["matched"] < 0
                    or type(case.get("event_count")) is not int
                    or case["event_count"] < 0
                    or e["correlation"] != case.get("correlation")
                    or not number(case.get("window"))
                    or e["window"] < case["window"]
                ):
                    reasons.add("unobserved_events:" + key)
                elif e["matched"] != case["event_count"]:
                    failures.add("event_count:" + key)
            elif row.get(field) is not True:
                if field != "cleanup" and row.get(field) is False:
                    failures.add(field + ":" + key)
                else:
                    reasons.add("unverified_" + field + ":" + key)
    inquiry = plan.get("inquiry")
    diagnosis = None
    if reasons:
        recommendation = None
    elif inquiry:
        measured = {c["id"]: rows[c["observe"]["case"]]["actual"][c["observe"]["field"]]
                    for c in plan["checks"] if "observe" in c}
        diagnosis = investigate(plan, measured)
        recommendation = diagnosis["next_check"]
        if recommendation:
            probe = _indexed(plan["checks"])[recommendation["id"]]
            recommendation["procedure"] = probe["procedure"]
        if diagnosis["state"] == "revise_hypotheses":
            reasons.add("no_prediction_matches")
        if inquiry["kind"] == "hypothesis":
            reasons.add("unverified_claim")
    return dict(
        diagnosis=diagnosis, external_authority=False,
        outcome="unknown" if reasons else "fail" if failures else "pass",
        problems=sorted(reasons),
        differences=sorted(failures),
        origins=len(origins),
        next_check=recommendation,
        covered=sorted(rows.keys() & cases.keys()),
    )


def assess(packet):
    if isinstance(packet, dict) and packet.get("phase") == "compare-projections":
        return compare_projections(packet)
    if isinstance(packet, dict) and packet.get("phase") == "preflight":
        if set(packet) != {"phase", "plan"}:
            return dict(ready=False, problems=["unexpected_preflight_fields"], frozen=None)
        return preflight(packet["plan"])
    try:
        return _assess(packet)
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError, RecursionError):
        return dict(
            outcome="unknown",
            problems=["invalid_or_missing_evidence"],
            differences=[],
            covered=[],
            origins=0,
            next_check=None,
        )


def compare_projections(packet):
    """Compare independent, unordered keyed collections against sourced partial rows.

    A view declares its own membership scope. A disagreement describes the captured data,
    never the component responsible. The forecast journal owns provenance and timing.
    """
    problems, differences = [], []
    try:
        if set(packet) - {"views", "observed", "phase"} or packet.get("phase", "compare-projections") != "compare-projections":
            raise ValueError("unexpected comparison fields")
        views = _indexed(packet["views"])
        observed = packet["observed"]
        if not views or not isinstance(observed, dict) or not observed.keys() <= views.keys():
            raise ValueError("invalid view selection")
        for view_id, rule in sorted(views.items()):
            key, rows, closed = rule["key"], rule["expected"], rule["closed"]
            if (not text(rule["source"]) or not text(key) or type(closed) is not bool
                    or not isinstance(rows, list) or not (closed or rows)):
                problems.append([view_id, "unverified_scope"])
                continue
            def identifier(item):
                if not isinstance(item, dict) or type(item.get(key)) not in (str, int):
                    raise ValueError("invalid identifier")
                return canonical(item[key])
            expected = {identifier(row): row for row in rows}
            if len(expected) != len(rows):
                problems.append([view_id, "ambiguous_forecast"])
                continue
            if view_id not in observed:
                problems.append([view_id, "unobserved"])
                continue
            data = observed[view_id]
            if not isinstance(data, list):
                differences.append([view_id, "expected_array"])
                continue
            seen = set()
            for item in data:
                try:
                    token = identifier(item)
                except ValueError:
                    differences.append([view_id, "invalid_key"])
                    continue
                if token in seen:
                    differences.append([view_id, "duplicate_key", token])
                seen.add(token)
                if token not in expected:
                    if closed:
                        differences.append([view_id, "extra", token])
                    continue
                for field, value in expected[token].items():
                    if field not in item or canonical(item[field]) != canonical(value):
                        differences.append([view_id, "mismatch", token, field])
            differences.extend([view_id, "missing", token] for token in expected.keys() - seen)
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        problems.append(["invalid_projection_packet"])
    return dict(outcome="unknown" if problems else "fail" if differences else "pass",
                differences=sorted(differences), problems=sorted(problems), external_authority=False)
