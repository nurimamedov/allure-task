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


SHARED = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SHARED / "assurance"))


def request_locations(request, location, value):
    if type(request) is not dict or type(value) not in (int, str):
        raise ValueError("Expected a JSON object and an integer or string oracle")
    key = r"[a-zA-Z_][a-zA-Z_0-9]*"
    if not isinstance(location, str) or "[]" not in location or not re.fullmatch(
        rf"(?:{key}(?:\[\])?\.)+{key}", location
    ):
        raise ValueError("Specify an array field path, e.g. items[].id")
    nodes = [("", request)]
    for token in location.split("."):
        array = token.endswith("[]")
        field = token[:-2] if array else token
        next_nodes = []
        for prefix, obj in nodes:
            if type(obj) is not dict or field not in obj:
                continue
            item = obj[field]
            path = f"{prefix}.{field}" if prefix else field
            if array:
                if type(item) is list:
                    next_nodes.extend((f"{path}[{i}]", v) for i, v in enumerate(item))
            else:
                next_nodes.append((path, item))
        nodes = next_nodes
    return [path for path, v in nodes if type(v) is type(value) and v == value]


def parameter_oracle(packet):
    matches = request_locations(packet["request"], packet["location"], packet["value"])
    result = dict(matches=matches, decision="review", source=None, kotlin=None)
    if len(matches) != 1:
        return result
    proof = packet.get("rule") or {}
    if not isinstance(proof, dict):
        raise ValueError("Invalid rule")
    # A precedent is a reason to investigate. It is not a normative constraint.
    if proof.get("location") != packet["location"] or proof.get("kind") not in ("regression", "contract"):
        return result
    source = proof.get("source")
    if not isinstance(source, str) or not source.strip():
        return result
    path = matches[0]
    result.update(decision=proof["kind"], source=source,
                  kotlin=f'expect(root.path("parameterName").textValue() == "{path}", "Expected parameter path {path}")')
    return result


def response_program(api, schemas, route, obligations=(), *, collections=None, method="POST", status=200, media="application/json"):
    """Project reachable OpenAPI nodes to the graph consumed in Kotlin assertions."""
    paths = [p for p in api if p == route] if route.startswith("/") else [
        p for p in api if p.endswith("/" + route)]
    roots = [api[p][method.lower()]["responses"][str(status)] for p in paths
             if method.lower() in api[p] and str(status) in api[p][method.lower()]["responses"]]
    if len(roots) != 1:
        raise ValueError("Expected one matching operation")
    graph, refs, origins = [], {}, {}
    def node(s):
        i = len(graph)
        g = {}
        graph.append(g)
        if "type" in s:
            g["kind"] = s["type"]
        if s.get("nullable") is True:
            g["nullable"] = True
        if "$ref" in s:
            key = s["$ref"].split("/")[-1]
            if origins.setdefault(key, s["$ref"]) != s["$ref"]:
                raise ValueError("Conflicting schema references")
            if key not in refs:
                refs[key] = len(graph)
                node(schemas[key])
            g["ref"] = refs[key]
        if "required" in s:
            g["required"] = s["required"]
        if "allOf" in s:
            g["also"] = [node(x) for x in s["allOf"]]
        if s.get("properties"):
            g["props"] = {k: node(v) for k,v in s["properties"].items()}
        if "items" in s:
            g["each"] = node(s["items"])
        if "discriminator" in s:
            disc = s["discriminator"]
            g["switch"] = disc["propertyName"]
            g["map"] = {k: node({"$ref": v}) for k,v in disc["mapping"].items()}
        elif s.get("anyOf") or s.get("oneOf"):
            opts = s.get("anyOf", s.get("oneOf"))
            parts = [schemas[opt["$ref"].split("/")[-1]] for opt in opts]
            # A branch is deterministic only if a required field identifies it uniquely.
            variants = {}
            for prop in sorted(set.intersection(*(set(x.get("required", [])) for x in parts))):
                values = [x.get("properties", {}).get(prop, {}).get("enum") for x in parts]
                if not all(isinstance(codes, list) and codes for codes in values):
                    continue
                codes = [v for group in values for v in group]
                if all(isinstance(v, str) and v for v in codes) and len(set(codes)) == len(codes):
                    variants[prop] = values
            if len(variants) != 1:
                raise ValueError("Provide an unambiguous schema discriminator")
            prop, groups = next(iter(variants.items()))
            indices = [node(option) for option in opts]
            g.update(switch=prop, map={v: i for codes, i in zip(groups, indices) for v in codes})
        return i
    if media not in roots[0]["content"]:
        raise ValueError("Expected an explicit supported media type")
    node(roots[0]["content"][media]["schema"])
    for name, field, source in obligations:
        if not source or name not in refs or field not in schemas[name]["properties"]:
            raise ValueError("Missing source or unknown property")
        graph[refs[name]].setdefault("fs", {})[field] = source
    root = graph[graph[0].get("ref", 0)]
    for key, evidence in (collections or {}).items():
        if not evidence or key not in root.get("props", {}):
            raise ValueError("Unverified collection")
        pos = root["props"][key]
        if "ref" not in graph[pos] or "each" in graph[pos]:
            raise ValueError("Expected conflicting direct reference")
        graph.append({"kind": "array", "each": pos, "conflict": evidence})
        root["props"][key] = len(graph) - 1
    return graph


def kotlin_contract(graph):
    """Inline into the test, no runtime files or additional requests."""
    encoded = json.dumps(graph, separators=(",", ":"), ensure_ascii=True)
    if not graph or "$" in encoded or '"""' in encoded:
        raise ValueError("Invalid contract data")
    parts = [json.dumps(encoded[i:i+14000]) for i in range(0,len(encoded),14000)]
    return 'val graph = mapper.readTree(listOf(' + ','.join(parts) + ').joinToString(""))\n' + r'''
val todo = java.util.ArrayDeque<Triple<Int, JsonNode, String>>()
val visited = mutableSetOf<Pair<Int, String>>()
todo.add(Triple(0, root, ""))
while (todo.isNotEmpty()) {
    val (index, value, pointer) = todo.removeFirst()
    if (!visited.add(index to pointer)) continue
    val rule = graph[index]
    if (rule.has("conflict")) {
        println("DOC $pointer " + rule["conflict"].textValue())
    }
    if (value.isNull) {
        expect(rule.path("nullable").asBoolean(false), "NULL $pointer")
        continue
    }
    val kind = rule.path("kind").asText("")
    val correct = when (kind) {
        "" -> true
        "object" -> value.isObject
        "array" -> value.isArray
        "integer" -> value.isIntegralNumber
        "number" -> value.isNumber
        "string" -> value.isTextual
        "boolean" -> value.isBoolean
        else -> false
    }
    if (!correct) {
        expect(false, "TYPE $pointer expected=$kind actual=${value.nodeType}")
        continue
    }
    if (rule.has("ref")) todo.add(Triple(rule["ref"].intValue(), value, pointer))
    rule.path("also").forEach { todo.add(Triple(it.intValue(), value, pointer)) }
    if (rule.has("switch")) {
        val key = rule["switch"].textValue()
        val branch = rule["map"].path(value.path(key).textValue() ?: "")
        expect(branch.isInt, "BRANCH $pointer/$key")
        if (branch.isInt) todo.add(Triple(branch.intValue(), value, pointer))
    }
    rule.path("required").forEach {
        val key = it.textValue()
        expect(value.has(key), "API $pointer/$key")
    }
    rule.path("fs").fields().forEach { (key, ref) ->
        expect(value.has(key), "FS $pointer/$key " + ref.textValue())
    }
    rule.path("props").fields().forEach { (key, child) ->
        if (value.has(key)) todo.add(Triple(child.intValue(), value[key], "$pointer/$key"))
    }
    if (rule.has("each") && value.isArray) value.forEachIndexed { pos, item ->
        todo.add(Triple(rule["each"].intValue(), item, "$pointer/$pos"))
    }
}
'''


STAND_MODES = ("any-authorized", "real-only", "none")


def stand_problem(stand, *, for_run=False):
    if not isinstance(stand, dict) or not isinstance(stand.get("host", ""), str):
        return "stand: expected an object with a host string"
    mode = stand.get("mode", "any-authorized")
    if mode not in STAND_MODES:
        return "stand: invalid mode"
    if mode == "none" and (for_run or stand.get("host")):
        return "stand: mode none excludes discovery and execution"
    if mode == "real-only" and (for_run or stand.get("host") or stand.get("kind")):
        if for_run and not stand.get("host", "").strip():
            return "stand: real-only requires an identified host"
        evidence = stand.get("kind_evidence")
        if stand.get("kind") != "real" or not isinstance(evidence, str) or not evidence.strip():
            return "stand: real-only requires kind=real and kind_evidence for the selected host"


def init_task(repo, cases, target, output, stand_mode="any-authorized", target_branch=None):
    if stand_mode not in STAND_MODES:
        raise ValueError("Invalid stand mode")
    if target_branch:
        ref = "refs/remotes/origin/" + target_branch
        if target_branch.startswith(("-", "origin/", "refs/")) or subprocess.run(
                ["git", "check-ref-format", ref], capture_output=True).returncode:
            raise ValueError("Supply the target branch without origin/ or refs/")
        if subprocess.run(["git", "-C", str(repo), "show-ref", "--verify", "--quiet", ref]).returncode:
            import shlex
            refspec = shlex.quote(f"refs/heads/{target_branch}:{ref}")
            raise ValueError(f"Target not available locally. In the checkout run git fetch --no-tags origin {refspec}")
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
        "excluded": [], "stand": {"host": "", "mode": stand_mode}, "runs": [],
        "jira": {"searches": [], "candidates": [], "fields": {}},
        "mr": {}, "authorization": [],
    }
    if target_branch:
        data["mr"]["target_branch"] = target_branch
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return {"task": str(dest), "source": source,
            "cases": [{"id": c["id"], "matches": c["matches"]} for c in data["cases"]],
            "next": "Fill selected scenarios, requirements and style examples. " +
                    ("Use compile and static review only." if stand_mode == "none" else "Record allowed stand evidence before a run.")}


REQUIREMENT_KINDS = ("confluence", "openapi", "yaml", "business", "functional", "гфс", "фс", "spec", "jira")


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


def selected_cases(task):
    excluded = {str(item["id"]) for item in task.get("excluded", [])
                if isinstance(item, dict) and item.get("id") and item.get("reason")
                and not item.get("case") and not item.get("scenarios")}
    return [case for case in task.get("cases", [])
            if case.get("scenarios") or str(case.get("id")) not in excluded]


def check_sources(task):
    """Before the first test edit: every selected CASE has an expectation tied to versioned sources,
    at least one requirement beyond the Allure card (or a recorded reason), and no open conflict."""
    problem = stand_problem(task.get("stand", {}))
    problems = [problem] if problem else []
    sources = {}
    for src in task.get("sources", []):
        sid = src.get("id") if isinstance(src, dict) else None
        if not isinstance(sid, (str, int)) or isinstance(sid, bool) or not str(sid).strip():
            problems.append("source: missing or invalid id")
            continue
        sid = str(sid).strip()
        if sid in sources:
            problems.append(f"duplicate source id: {sid}")
            continue
        sources[sid] = src
    for sid, src in sources.items():
        if (any(src.get(k) for k in ("ambiguous", "obsolete", "truncated", "tiedPageIds", "archived"))
                or src.get("complete", True) is not True or src.get("applicable", True) is not True):
            problems.append(f"source {sid}: ambiguous, incomplete or inapplicable")
        if not _versioned(src):
            marker = "spec revision, YAML sha+ref, Allure snapshot/changeId"
            if re.search("code|gitlab", str(src.get("kind", "")), re.I):
                marker = "code requires sha or ref of the inspected version"
            problems.append(f"source {sid}: no version marker ({marker})")
    cases = selected_cases(task)
    if not cases:
        problems.append("task: no selected cases")
    problems.extend(selection_problems(cases))
    for case in cases:
        if not case.get("scenarios"):
            problems.append(f"case {case.get('id')}: select scenarios or record an exclusion with a reason")
        for sc in case.get("scenarios", []):
            label = f"{case.get('id')} {sc.get('case') or sc.get('selector') or '?'}"
            if not str(sc.get("expected") or "").strip():
                problems.append(f"{label}: expected result not recorded")
            ids = _source_ids(sc.get("sources"))
            if not ids:
                problems.append(f"{label}: no sources")
                continue
            unknown = [i for i in ids if i not in sources]
            if unknown:
                problems.append(f"{label}: unknown source ids {unknown}")
            kinds = [str(sources[i].get("kind", "")).lower() for i in ids if i in sources]
            if not any(any(k in kind for k in REQUIREMENT_KINDS) for kind in kinds) and not str(sc.get("requirement_check") or "").strip():
                problems.append(f"{label}: only the Allure card; add the spec, API contract or business requirement or record requirement_check with the reason")
    def resolved(row):
        if not isinstance(row, dict) or row.get("ambiguous") or row.get("state") != "resolved":
            return False
        if row.get("verdict") not in ("resolved", "applicable", "superseded", "out_of_scope"):
            return False
        basis = row.get("basis")
        ref = str(row.get("source") or "").strip()
        return (ref in sources and isinstance(basis, str) and len(basis.split()) >= 2
                and not re.search(r"(?i)\b(?:unknown|unresolved|tbd|todo|не решено|неизвестно|уточнить)\b", basis))

    for conflict in task.get("conflicts", []) or []:
        if not resolved(conflict):
            problems.append(f"conflict {(conflict.get('id') or conflict.get('case') or '?') if isinstance(conflict, dict) else conflict}: "
                            "record state=resolved, verdict, source and basis before editing")
    return {"ready": not problems, "problems": sorted(set(problems))}


CASE_NUMBER = re.compile(r"(?i)\bcase[\s_]*0*(\d+(?:[._]\d+)*)\b")


def case_number(label):
    match = CASE_NUMBER.search(label)
    if match:
        return match[1].replace("_", ".")
    if re.fullmatch(r"\d+(?:[._]\d+)*", label):
        return re.sub(r"^0+(?=\d)", "", label.replace("_", "."))
    return None


def selection_problems(cases):
    """Catch duplicate imports before editing and overlapping invocations before a run."""
    variants = {}
    methods = {}
    for card in cases:
        cid = str(card.get("id")).strip()
        for sc in card.get("scenarios", []):
            label = str(sc.get("case", "")).strip()
            number = case_number(label) or label
            module = str(sc.get("module") or "").strip()
            selector = str(sc.get("selector") or "").strip()
            index = str(sc.get("parameter", ""))
            if "parameter" in sc and not re.fullmatch(r"[1-9]\d*", index):
                yield f"{cid} CASE {number}: parameter must be an explicit positive result index"
            if number:
                prior = variants.setdefault((cid, number), [])
                # Missing draft fields cannot distinguish two variants.
                variant = (module, selector, index)
                if any(all(not a or not b or a == b for a, b in zip(variant, old)) for old in prior):
                    yield f"{cid} CASE {number}: duplicate selection, merge steps or distinguish method and parameter"
                prior.append(variant)
            if module and selector:
                bound = methods.setdefault((cid, module, selector), [])
                if any(old != number and (not idx or not index or idx == index) for old, idx in bound):
                    yield f"{cid} CASE {number}: {selector} invocation already selected in this card"
                bound.append((number, index))


def request_matches(rule, row):
    """Require an exact saved HTTP call in addition to the CASE identity."""
    if not isinstance(rule, dict):
        return False
    common = {"origin", "method", "path"}
    per_call = set(rule) == common | {"sequence"}
    if not per_call:
        common.add("query_keys")
        if not isinstance(rule.get("query_keys"), list):
            return False
        if "query_pairs" in rule:
            if not isinstance(rule["query_pairs"], list):
                return False
            common.add("query_pairs")
        if set(rule) not in (common | {"body"}, common | {"sequence"}):
            return False
    if not all(isinstance(rule[k], str) and rule[k] for k in ("origin", "method", "path")):
        return False
    sequence = rule["sequence"] if "sequence" in rule else [{"body": rule["body"]}]
    if not isinstance(sequence, list) or not sequence:
        return False
    ids = {}

    def matches(want, got):
        if isinstance(want, dict) and set(want) == {"$positive_id"}:
            key = want["$positive_id"]
            return (isinstance(key, str) and bool(key) and type(got) is int and got > 0
                    and ids.setdefault(key, got) == got)
        if type(want) is not type(got):
            return False
        if isinstance(want, dict):
            return want.keys() == got.keys() and all(matches(want[k], got[k]) for k in want)
        if isinstance(want, list):
            return len(want) == len(got) and all(matches(a, b) for a, b in zip(want, got))
        return got != "[REDACTED]" and got == want

    try:
        from http_evidence import extract_http
        for position, entry in enumerate(sequence, 1):
            if not isinstance(entry, dict):
                return False
            entry = entry.copy()
            check_status = "http" in entry
            status = entry.pop("http", None)
            if check_status and (type(status) is not int or not 100 <= status <= 599):
                return False
            if per_call:
                pairs = entry.pop("query_pairs", None)
                if not isinstance(pairs, list):
                    return False
            else:
                pairs = rule.get("query_pairs")
            observed = extract_http(row, rule["path"], method=rule["method"], occurrence=position,
                                    expected_query_keys=rule.get("query_keys"), expected_count=len(sequence),
                                    expected_query_pairs=pairs)
            if check_status and (type(observed.get("http")) is not int or observed["http"] != status):
                return False
            if "response_fields" in entry:
                fields = entry.pop("response_fields")
                if not check_status or not isinstance(fields, dict) or not fields:
                    return False
                if observed.get("response_body_present") is not True:
                    return False
                for pointer, value in fields.items():
                    if not isinstance(pointer, str) or not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
                        return False
                    node = observed["response"]
                    for part in pointer[1:].split("/"):
                        key = part.replace("~1", "/").replace("~0", "~")
                        if isinstance(node, dict) and key in node:
                            node = node[key]
                        elif isinstance(node, list) and re.fullmatch("0|[1-9][0-9]*", key) and int(key) < len(node):
                            node = node[int(key)]
                        else:
                            return False
                    if not matches(value, node):
                        return False
            if observed["origin"] != rule["origin"]:
                return False
            if set(entry) == {"absent"} and entry["absent"] is True:
                if observed["request_body_present"]:
                    return False
            elif set(entry) == {"body"}:
                if not observed["request_body_present"] or not matches(entry["body"], observed["request"]):
                    return False
            else:
                return False
        return True
    except (OSError, TypeError, ValueError):
        return False
    finally:
        sys.path.pop(0)


def display_matches(scenario, row):
    if "wire_request" in scenario:
        rule = scenario["wire_request"]
        if not request_matches(rule, row):
            return False
    label = str(scenario.get("case", "")).strip()
    display = str(row.get("display") or "").strip()
    expected = scenario.get("result_display")
    if expected is not None and (not display or display != expected):
        return False
    number = case_number(label)
    observed = {n.replace("_", ".") for n in CASE_NUMBER.findall(display)}
    if observed and number:
        return observed == {number}
    if expected or row.get("idx") is None:
        return True
    return bool(label and re.match(re.escape(label) + r"(?!\w|\.\d)", display, re.I))


def linked_ids(row):
    links = row.get("links") or []
    if not isinstance(links, list):
        return set()
    return {m[1] for item in links
            if (m := re.fullmatch(r"(?:https?://[^/]+/(?:project/\d+/)?test-cases/)?(\d+)/?(?:[?#].*)?", str(item)))}


def runtime_matches(key, observed, expected):
    if not (isinstance(observed, str) and isinstance(expected, str)):
        return False
    if key == "commit":
        return (all(re.fullmatch("[a-f0-9]{7,40}", s) for s in (observed, expected))
                and (observed.startswith(expected) or expected.startswith(observed)))
    return observed == expected or observed == expected + "-SNAPSHOT"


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
    problem = stand_problem(stand, for_run=True)
    problems = [problem] if problem else []
    for name in ("source", "source_after"):
        observed = meta.get(name)
        if not isinstance(observed, dict) or any(observed.get(k) != current[k]
                               for k in ("repository", "head", "fingerprint")):
            problems.append(f"{name}: report does not prove the current source snapshot")
    verify_stand = bool(stand.get("expected_services"))
    if (verify_stand or "config_restored" in meta) and meta.get("config_restored") is not True:
        problems.append("stand: config restoration is not confirmed")
    if (verify_stand or "ips_after" in meta) and (not meta.get("ips") or meta["ips"] != meta.get("ips_after")):
        problems.append("stand: runtime IP changed or is missing")
    expected_host = stand.get("host", "")
    if not expected_host or expected_host.lower() != str(meta.get("host", "")).lower():
        problems.append("stand: selected host is missing or differs from the run")
    comparison = meta.get("service_comparison") if isinstance(meta.get("service_comparison"), dict) else {}
    for name, expected in (stand.get("expected_services") or {}).items():
        data = comparison.get(name)
        if not data:
            problems.append(f"runtime {name}: not recorded; rerun with --runtime-service {name}")
            continue
        if data.get("status") != "stable" or data.get("before") != data.get("after"):
            problems.append(f"runtime {name}: unstable or unavailable observations")
        for side in ("before", "after"):
            seen = (data.get(side) or {})
            for key in ("commit", "version"):
                want = (expected or {}).get(key)
                got = seen.get(key)
                if want and not runtime_matches(key, got, want):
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
    for case in selected_cases(task):
        selected = case.get("scenarios", [])
        if not selected:
            problems.append(f"case {case.get('id')}: selected scenarios are not recorded")
        scenarios.extend((case.get("id"), item) for item in selected)
    if not scenarios:
        problems.append("task: no selected scenarios")
    scenario_results = []
    source_links = {}
    owners = {}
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
            ids = linked_ids(row)
            origin = "report"
            if not ids and not row.get("links") and str(case_id).isdigit():
                # Some adapters omit Allure links. Use the verified checkout, never task.matches.
                origin = "source"
                if case_id not in source_links:
                    source_links[case_id] = set(allure_lookup(task["repository"], str(case_id)))
                if (module, selector) in source_links[case_id] or (module, cls) in source_links[case_id]:
                    ids = {str(case_id)}
            if str(case_id) not in ids:
                problems.append(f"{label}: unconfirmed Allure ID {case_id} for {selector}")
                continue
            if not display_matches(scenario, row):
                problems.append(f"{label}: result display {row.get('display')!r} does not identify this CASE or its required request")
                continue
            key = (module, selector, str(row.get("idx")))
            group = scenario.get("shared_result")
            previous = owners.setdefault(key, {})
            if previous and (not isinstance(group, str) or not group.strip() or str(case_id) in previous
                             or any(value != group for value in previous.values())):
                problems.append(f"{label}: result already used by another selected CASE")
                continue
            previous[str(case_id)] = group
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
                            "identity_source": origin, "display": row.get("display"),
                            "artifacts": artifacts, "observations": row.get("observations", []),
                            "ambiguous": bool(row.get("ambiguous") or row.get("disagree")
                                              or row.get("invalid"))})
        scenario_results.append({"allure_case_id": case_id, "case": label, "selector": selector,
                                 "module": module, "parameter": scenario.get("parameter"),
                                 "stand": meta.get("host"), "results": results,
                                 "runtime": meta.get("service_comparison", "not recorded")})
        if not results or any(r.get("status") not in ("passed", "failed") for r in matched):
            problems.append(f"{label}: selected scenario was not fully executed")
        if method and "parameter" not in scenario and any(r.get("idx") is not None for r in matched):
            problems.append(f"{label}: record parameter indices to prove each CASE mapping")
    counts = dict(Counter(r.get("status", "unknown") for r in rows))
    return {"evidence_consistent": not problems, "all_passed": not problems and bool(rows) and all(
        r.get("status") == "passed" for r in rows), "counts": counts, "problems": problems,
        "source": current, "scenarios": scenario_results,
        "note": "Artifacts are not proof of message content; inspect observations and attachments"}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    commands = ap.add_subparsers(dest="command", required=True)
    for command in ("compare-projections", "kotlin-contract"):
        commands.add_parser(command, help="Check scoped observations or generate structural Kotlin checks").add_argument("packet")
    paths = commands.add_parser("parameter-path", help="Resolve an array field in the original payload")
    paths.add_argument("packet")
    init = commands.add_parser("init", help="Create task context without network calls or overwriting")
    init.add_argument("--repo", required=True)
    init.add_argument("--case", action="append", required=True, dest="cases")
    init.add_argument("--target", action="append", default=[], metavar="PRODUCT=VERSION",
                      help="Target version of each product under test, e.g. --target billing=2.4.0")
    init.add_argument("--stand-mode", choices=STAND_MODES, default="any-authorized")
    init.add_argument("--target-branch", help="Check origin/BRANCH locally and save the MR target")
    init.add_argument("--out", required=True)
    snap = commands.add_parser("snapshot", help="Print current source identity without raw content")
    snap.add_argument("--repo", required=True)
    sources = commands.add_parser("check-sources", help="Before the first edit: versioned requirement sources per CASE")
    sources.add_argument("task")
    decision = commands.add_parser("assess", help="Evaluate a frozen CASE evidence packet without writing")
    decision.add_argument("packet")
    verify = commands.add_parser("verify-run", help="Check source identity and scenario coverage")
    verify.add_argument("task")
    verify.add_argument("report")
    for name in ("review-plan", "review-run"):
        sub = commands.add_parser(name, help="Freeze or replay a scoped HTTP review against saved Allure artifacts")
        sub.add_argument("task", type=Path)
        if name == "review-run":
            sub.add_argument("report", type=Path)
        sub.add_argument("--database", required=True, type=Path)
        sub.add_argument("--key", required=True)
    args = ap.parse_args()
    try:
        if args.command in ("review-plan", "review-run"):
            import os
            os.umask(0o077)
            from run_review import execute
            problem = stand_problem(json.loads(args.task.read_text()).get("stand", {}), for_run=True)
            if problem:
                raise ValueError(problem)
            result = execute(args, check_sources, selected_cases, verify_run, snapshot)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return int(result.get("outcome", "ready") not in ("ready", "pass"))
        if args.command == "compare-projections":
            from decisions import compare_projections
            result = compare_projections(json.loads(Path(args.packet).read_text()))
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return int(result["outcome"] != "pass")
        if args.command == "kotlin-contract":
            packet = json.loads(Path(args.packet).read_text())
            for required in ("method", "status", "media", "route"):
                if not packet.get(required):
                    raise ValueError("Missing explicit operation field: " + required)
            print(kotlin_contract(response_program(**packet)))
            return 0
        if args.command == "parameter-path":
            result = parameter_oracle(json.loads(Path(args.packet).read_text()))
            print(json.dumps(result, ensure_ascii=False))
            return 1 if result["decision"] == "review" else 0
        if args.command == "init":
            pairs = [item.partition("=") for item in args.target]
            target = {name.strip(): version.strip() for name, _, version in pairs}
            if not target or any(not name or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version)
                                 for name, version in target.items()):
                raise ValueError("Supply at least one explicit target version, e.g. --target billing=2.4.0")
            result = init_task(args.repo, args.cases, target, args.out, args.stand_mode, args.target_branch)
        elif args.command == "assess":
            from decisions import assess
            result = assess(json.loads(Path(args.packet).read_text()))
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return int(not result.get("ready", result.get("outcome") == "pass"))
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
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError, subprocess.CalledProcessError) as error:
        # Do not echo command stderr: a configured Git transport may contain credentials.
        print(json.dumps({"error": str(error) if not isinstance(error, subprocess.CalledProcessError)
                          else "Git source inspection failed"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
