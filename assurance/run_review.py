"""Bind the offline journal to the selected test, task sources and captured HTTP calls."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import urlsplit
import json
import re
import sqlite3

from replay import replay
from review import review
from decisions import canonical, freeze, preflight, role_names, text
from http_evidence import extract_http, validate_path, _read


class ReviewError(ValueError):
    """Safe diagnostic for a missing contract field."""


def _digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def _expect(call, setup):
    expected = dict(call["expected"])
    try:
        validate_path(expected["path"], call.get("path_from"))
    except (TypeError, ValueError):
        raise ReviewError("use an exact path or bind one ID via path_from") from None
    presence = call.get("presence", {})
    if not isinstance(presence, dict) or not all(
            re.fullmatch(r"/(?:request|response)/(?:[^~/]|~[01])+(?:/(?:[^~/]|~[01])+)*", k)
            and type(v) is bool and (v or k not in expected) for k, v in presence.items()):
        raise ReviewError("invalid or conflicting field presence")
    roles = role_names(setup)
    if roles:
        if "roles" in expected and sorted(expected["roles"]) != roles:
            raise ReviewError("roles disagree with the case setup")
        expected["roles"] = roles
    if ("roles" in expected) != bool(call.get("role_path")):
        raise ReviewError("record the role set and the SSO variant path together")
    if not any(k in expected for k in ("response", "response_body_present")) and not any(
            k.startswith("/response/") for k in expected.keys() | presence.keys()):
        raise ReviewError("missing response check")
    if not any(k in expected for k in ("request", "request_body_present")) and not any(
            k.startswith("/request/") for k in expected.keys() | presence.keys()):
        raise ReviewError("missing request check")
    if call.get("role_path") and call.get("role_scope") not in ("setup", "effective"):
        raise ReviewError("role_scope must state setup or effective")
    if call.get("role_path") and not expected.get("role_origin"):
        raise ReviewError("missing SSO origin")
    if not expected.get("origin"):
        raise ReviewError("missing HTTP origin")
    if expected.get("query_present", False) is not False:
        raise ReviewError("query parameters require separate evidence")
    expected["query_present"] = False
    for key in expected:
        if key not in {"http", "method", "path", "roles", "request", "response",
                       "request_body_present", "response_body_present", "origin", "role_origin", "query_present"} and not key.startswith(("/request/", "/response/")):
            raise ReviewError("unsupported HTTP expectation")
    for field in ("request", "response"):
        if field + "_body_present" in expected and type(expected[field + "_body_present"]) is not bool:
            raise ReviewError("body presence must be boolean")
        if field in expected or any(k.startswith("/" + field + "/") for k in expected.keys() | presence.keys()):
            if expected.get(field + "_body_present", True) is not True:
                raise ReviewError("conflicting body presence checks")
            expected[field + "_body_present"] = True
    if presence:
        expected["presence"] = presence
    if "same" in call:
        if not isinstance(call["same"], dict) or not call["same"] or not all(
                a.startswith("/response/") and b.startswith("/request/") for a, b in call["same"].items()):
            raise ReviewError("invalid response/request references")
        expected["same"] = {key: True for key in call["same"]}
    if "sizes" in call:
        if not isinstance(call["sizes"], dict) or not call["sizes"] or not all(
                k.startswith(("/response/", "/request/")) and type(n) is int and n >= 0
                for k, n in call["sizes"].items()):
            raise ReviewError("invalid array lengths")
        expected["sizes"] = call["sizes"]
    return expected


def _variant_key(binding, route, occurrence, body):
    return (binding["card"], binding["module"], binding["selector"], route["origin"],
            re.sub(r"[{][^{}]+[}]", "{}", route["path"]), route["method"], occurrence or 1, _digest(body))


def build_plan(task, selected, source):
    spec = task["review"]
    services = task["stand"]["expected_services"]
    service = spec["service"]
    if service not in services or any(
            not re.fullmatch(r"[0-9a-f]{7,40}", x.get("commit", "")) or
            x.get("version", "").removesuffix("-SNAPSHOT") != task["target"].get(k.split("/")[0])
            for k, x in services.items()):
        raise ReviewError("expected_services needs explicit versions and commits")
    refs = {str(s["id"]): s for s in task["sources"]}
    scope, sources, seen = [], {}, set()
    projections = {}
    for card in selected:
        for sc in card["scenarios"]:
            ids = [str(i) for i in sc["sources"]]
            assigned = [refs[i] for i in ids]
            kinds = {r["kind"].lower() for r in assigned}
            if not ({"allure"} <= kinds and kinds & {"yaml", "openapi"} and kinds & {"confluence", "фс", "spec"}):
                raise ReviewError("bind the card, functional requirement and API contract")
            for s in assigned:
                sid = str(s["id"])
                if s["kind"].lower() in {"yaml", "openapi"}:
                    if (not re.fullmatch(r"[0-9a-f]{40}", s.get("sha", "")) or
                            s.get("ref") not in {"develop/" + v for v in task["target"].values()}):
                        raise ReviewError("YAML must pin a target release and a full SHA")
                sources[sid] = dict(id=sid, origin=s["kind"], revision=str(s.get("revision") or s.get("sha")
                    or s.get("changeId") or ""), clause=s.get("quote"), applicable=True, complete=True)
            primary, = [s for s in assigned if s["kind"].lower() == "allure" and
                          re.search(r"/test-cases/" + re.escape(str(card["id"])) + r"(?:[/?#]|$)", s.get("url", ""))]
            if type(primary.get("changeId")) is not int or primary["changeId"] <= 0 or str(
                    primary.get("revision", primary["changeId"])) != str(primary["changeId"]):
                raise ReviewError("missing or conflicting Allure revision")
            setup = primary["precondition"]
            if role_names(setup) != role_names(sc["fixture"]):
                raise ReviewError("case roles differ from the original precondition")
            if not setup:
                setup = sc["fixture"]
            if not isinstance(setup, str) or not text(setup):
                raise ReviewError("missing full precondition or explicit explanation")
            if not sc.get("calls"):
                raise ReviewError("selected scenario has no HTTP checks")
            binding = dict(module=sc["module"], selector=sc["selector"], parameter=sc.get("parameter"),
                           card=card["id"], case=sc["case"])
            if not text(binding["module"]) or not re.fullmatch(r"[^#\s]+#[^#\s]+", binding["selector"]):
                raise ReviewError("exact selector required")
            for call in sc["calls"]:
                if set(call) - {"id", "expected", "occurrence", "contrary", "role_path", "route_basis", "same", "sizes", "role_scope", "presence", "path_from", "same_request_reason"}:
                    raise ReviewError("unknown HTTP check option")
                expected = _expect(call, setup)
                for field in ("origin", "role_origin"):
                    if field not in expected:
                        continue
                    origin = urlsplit(expected[field])
                    if (origin.scheme not in ("http", "https") or origin.hostname != task["stand"]["host"]
                            or origin.username is not None or not origin.port or origin.path or origin.query or origin.fragment):
                        raise ReviewError("origin must pin the selected host, scheme and port")
                if not text(call.get("route_basis")):
                    raise ReviewError("state the route source and whether the public API is covered")
                occurrence = call.get("occurrence")
                if occurrence is not None and (type(occurrence) is not int or occurrence <= 0):
                    raise ReviewError("invalid HTTP occurrence")
                identity = (sc["module"], sc["selector"], str(sc.get("parameter")), expected["path"], expected["method"])
                if any(prev == identity and (idx is None or occurrence is None or idx == occurrence)
                       for prev, idx in seen):
                    raise ReviewError("one captured request cannot prove two checks")
                seen.add((identity, occurrence))
                if binding["parameter"] is not None:
                    fields = {k: v for k, v in expected.items() if k in ("request", "request_body_present")
                              or k.startswith("/request/")}
                    for section in ("presence", "sizes"):
                        fields[section] = {k: v for k, v in expected.get(section, {}).items() if k.startswith("/request/")}
                    group = _variant_key(binding, expected, occurrence, fields)
                    previous = projections.setdefault(group, binding["parameter"])
                    if previous != binding["parameter"] and not text(call.get("same_request_reason")):
                        raise ReviewError("indistinguishable request variants: check the differing field or state same_request_reason")
                scope.append(dict(id=call["id"], sources=ids, expected=expected, contrary=call["contrary"],
                    required=list(expected)+["runtime", "executed"], transport="http", binding=binding,
                    occurrence=occurrence, role_path=call.get("role_path"), route_basis=call["route_basis"],
                    same=call.get("same", {}), role_scope=call.get("role_scope"), precondition=setup))
                if "same_request_reason" in call:
                    if not text(call["same_request_reason"]):
                        raise ReviewError("explain why the request must repeat")
                    scope[-1]["same_request_reason"] = call["same_request_reason"]
                if call.get("path_from") is not None:
                    scope[-1]["path_from"] = call["path_from"]
    plan = dict(scope=scope, sha=services[service]["commit"], sources=list(sources.values()),
                causes=spec["causes"], checks=spec["checks"], source=source["fingerprint"],
                task_digest=_digest({k: task[k] for k in ("cases", "excluded", "stand", "function", "target", "sources", "review")}))
    if "inquiry" in spec:
        plan["inquiry"] = spec["inquiry"]
    check = preflight(plan)
    if not check["ready"]:
        raise ReviewError("plan incomplete: " + ", ".join(check["problems"]))
    return plan


def _present(http, pointer):
    parent, name = pointer.rsplit("/", 1)
    obj = _read(http, parent)
    if not isinstance(obj, dict):
        raise KeyError("missing parent object")
    return name.replace("~1", "/").replace("~0", "~") in obj


def observations(plan, report, service):
    comparison = report["meta"]["service_comparison"][service]
    evidence = dict(before=comparison["before"]["commit"], after=comparison["after"]["commit"], rows=[])
    notes = set()
    requests = {}
    used_pairs = set()
    for case in plan["scope"]:
        b = case["binding"]
        row, = [r for r in report["rows"] if r["module"] == b["module"] and
                r["cls"] + "#" + r["name"] == b["selector"] and str(r.get("idx")) == str(b["parameter"])]
        expected = case["expected"]
        result = dict(id=case["id"], actual={}, runtime=True, executed=row["status"] == "passed")
        evidence["rows"].append(result)
        try:
            http = extract_http(row, expected["path"], method=expected["method"],
                                occurrence=case["occurrence"], role_path=case["role_path"],
                                path_from=case.get("path_from"), origin=expected["origin"] if "path_from" in case else None)
            pair = (b["module"], b["selector"], str(b["parameter"]), http["pair_index"])
            if pair in used_pairs:
                result["reused_exchange"] = True
                notes.add("HTTP exchange already selected: " + case["id"])
            used_pairs.add(pair)
            if b["parameter"] is not None:
                body = (http["request_body_present"], http["request"])
                key = _variant_key(b, expected, case["occurrence"], body)
                previous = requests.setdefault(key, b["parameter"])
                if previous != b["parameter"] and not case.get("same_request_reason"):
                    result["duplicate_request"] = True
                    notes.add("same captured request as parameter " + str(previous) + ": " + case["id"])
            if "path_from" in case:
                # extract_http already required exact equality with the independently resolved setup ID.
                notes.add("resolved path " + case["id"] + ": " + http["path"])
                parts = http["path"].split("/")
                for i, part in enumerate(expected["path"].split("/")):
                    if part.startswith("{") and re.fullmatch(r"[1-9][0-9]*", parts[i]):
                        parts[i] = part
                http["path"] = "/".join(parts)
            if "roles_binding" in http:
                notes.add(http["roles_binding"])
            for key in expected:
                try:
                    if key == "presence":
                        value = {p: _present(http, p) for p in expected[key]}
                    elif key == "same":
                        value = {}
                        for left, right in case["same"].items():
                            x, y = _read(http, left), _read(http, right)
                            value[left] = type(x) in (int, str) and x != "" and canonical(x) == canonical(y)
                    elif key == "sizes":
                        arrays = {p: _read(http, p) for p in expected[key]}
                        value = {p: len(v) if isinstance(v, list) else None for p, v in arrays.items()}
                    else:
                        value = _read(http, key)
                    if "[REDACTED]" not in canonical(value):
                        result["actual"][key] = value
                except IndexError:
                    result["missing_element"] = True
                    notes.add("missing array element: " + case["id"] + " " + key)
                except KeyError:
                    notes.add("missing field or parent: " + case["id"] + " " + key)
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            notes.add("missing or ambiguous HTTP evidence: " + case["id"])
    return evidence, sorted(notes)


def check_prospective(meta, frozen_at):
    try:
        start = datetime.fromisoformat(meta["started_at"])
        ordered = datetime.fromisoformat(frozen_at) < start <= datetime.now(timezone.utc)
    except (KeyError, TypeError, ValueError):
        ordered = False
    if (not ordered or meta.get("config_restored") is not True or not meta.get("ips_after")
            or meta.get("ips") != meta["ips_after"]):
        raise ReviewError("missing prospective run, stand or restoration evidence")


def _run(args, check_sources, selected_cases, verify_run, snapshot):
    task = json.loads(args.task.read_text())
    if task["review"]["mode"] not in ("retrospective", "prospective"):
        raise ReviewError("review mode required")
    if not check_sources(task)["ready"]:
        raise ReviewError("resolve check-sources problems first")
    plan = build_plan(task, selected_cases(task), snapshot(task["repository"]))
    if not text(args.key):
        raise ReviewError("missing review key")
    if args.command == "review-plan":
        with closing(sqlite3.connect(args.database)) as db:
            return review(db, args.key, "forecast", dict(plan=plan, probability=task["review"]["probability"]))
    if not args.database.is_file():
        raise ReviewError("no forecast database")
    with closing(sqlite3.connect(args.database)) as db:
        row = db.execute("SELECT sha,at FROM forecast WHERE key=?", (args.key,)).fetchone()
        if not row or row[0] != freeze(plan):
            raise ReviewError("forecast missing or task, sources, roles, runtime or scope changed")
        report = json.loads(args.report.read_text())
        if task["review"]["mode"] == "prospective":
            check_prospective(report["meta"], row[1])
        archive = replay(report, args.report.parent)
        if not archive["archive_consistent"]:
            return dict(outcome="unknown", problems=["archive: " + k for k in archive["problems"]])
        verification = verify_run(task, report)
        if not verification["evidence_consistent"] or verification["source"]["fingerprint"] != plan["source"]:
            return dict(outcome="unknown", problems=verification["problems"] or ["source changed"])
        evidence, notes = observations(plan, report, task["review"]["service"])
        result = review(db, args.key, "observe", evidence)
        return dict(result, notes=notes, effective_roles_verified=False, test_counts=verification["counts"], report_digest=_digest(report),
                    mode=task["review"]["mode"], coverage="selected HTTP fields and test status only")


def execute(*args):
    try:
        result = _run(*args)
    except sqlite3.IntegrityError:
        result = dict(outcome="unknown", problems=["review key already used"])
    except (sqlite3.Error, OSError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RuntimeError):
        result = dict(outcome="unknown", problems=["invalid input, unreadable evidence or missing journal"])
    except ValueError as error:
        # Avoid echoing arbitrary input or captured bodies from parsers.
        message = str(error) if type(error) is ReviewError else "invalid input or incomplete mapping"
        result = dict(outcome="unknown", problems=[message])
    return dict(result, external_authority=False)
