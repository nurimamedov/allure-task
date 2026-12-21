"""Read local Surefire XML and Allure JSON for evidence replay. No test execution."""
import fnmatch
import glob
import json
import math
import os
import re
import time
import xml.etree.ElementTree as ET


def selector_problems(selectors, rows):
    problems = []
    for selector in selectors:
        cls, _, pattern = selector.partition("#")
        for method in pattern.split("+") if pattern else ["*"]:
            # Complex Surefire expressions need an explicit result mapping.
            if re.search(r"[\[\](),%]", method):
                problems.append(f"{selector}: cannot prove complex Surefire selector coverage")
            elif not any(r["cls"] == cls and fnmatch.fnmatchcase(r["name"], method) for r in rows):
                problems.append(f"{cls}#{method}: selected test produced no result")
    return problems


def first_causal_line(message, trace):
    trace = trace or ""
    causes = re.findall(r"^Caused by: (.+)$", trace, re.M)
    if causes:
        return causes[-1].strip()[:300]
    for ln in (message or "").splitlines() or trace.splitlines():
        if ln.strip():
            return ln.strip()[:300]
    return ""


def first_test_frame(trace):
    for ln in (trace or "").splitlines():
        ln = ln.strip()
        if ln.startswith("at ") and "Test." in ln:
            return ln[3:][:200]
    return ""


STAND_P = re.compile(r"ConnectException|ConnectTimeoutException|Connect to \S+ timed out|Connection refused|Connection reset|UnknownHost|NoRouteToHost|"
                     r"SocketTimeout|connect timed out|Read timed out|HttpHostConnect|NoNode|ConnectionLoss|"
                     r"не найдены инстансы|status code[^\n]{0,20}\b50[234]\b|\b50[234] (Bad Gateway|Service Unavailable|"
                     r"Gateway Timeout)|PSQLException: (Connection|The connection attempt)|"
                     r"FATAL: (the database system|too many connections)", re.I)
INFRA_P = re.compile(r"NoClassDefFoundError|ClassNotFoundException|OutOfMemoryError|NoSuchMethodError|"
                     r"ExceptionInInitializerError|ServiceConfigurationError|forked VM", re.I)
FIXTURE_P = re.compile(r"duplicate key|violates (foreign key|unique|not-null)|PSQLException|"
                       r"not found in (DB|database)|данные не найдены|NoSuchElementException", re.I)
TEST_P = re.compile(r"NullPointerException|ClassCastException|IndexOutOfBounds|"
                    r"UninitializedPropertyAccessException|lateinit property|MismatchedInputException|"
                    r"UnrecognizedPropertyException|InvalidDefinitionException|JsonParseException|"
                    r"IllegalArgumentException|NumberFormatException|KotlinNullPointer", re.I)
PRODUCT_P = re.compile(r"AssertionError|AssertionFailedError|MultipleFailuresError|ComparisonFailure|"
                       r"Expected status code|expected:|InternalServerError|status code[^\n]{0,20}\b500\b", re.I)


def classify(status, message, trace, in_setup):
    if status in ("passed", "skipped"):
        return ""
    blob = f"{message or ''}\n{trace or ''}"
    if STAND_P.search(blob):
        return "stand"
    if INFRA_P.search(blob):
        return "infra"
    if in_setup:
        return "fixture"
    if PRODUCT_P.search(message or "") or (PRODUCT_P.search(blob) and not TEST_P.search(message or "")):
        return "product"
    if FIXTURE_P.search(blob):
        return "fixture"
    if TEST_P.search(blob):
        return "test"
    return "product" if status == "failed" else "test"


def surefire_key(name):
    """'run(PosDictionaryCode)[3]' -> ('run', '3'); 'check()' -> ('check', None)."""
    m = re.match(r"^([^(\[]+)(?:\([^)]*\))?(?:\[(\d+)\])?", name or "")
    return (m.group(1).strip(), m.group(2)) if m else (name, None)


def invalid_artifact(src, path, error):
    return {"src": src, "file": path, "cls": "?", "name": os.path.basename(path), "idx": None,
            "status": "unknown", "message": f"invalid {src} artifact ({type(error).__name__})",
            "trace": "", "invalid": True}


def artifact_path(path, root):
    expected = os.path.join(os.path.realpath(root), os.path.relpath(path, root))
    if os.path.realpath(path) != expected:
        raise ValueError("symlinked evidence")
    return expected


def parse_surefire(mod_dir, since):
    rows = []
    for p in glob.glob(os.path.join(mod_dir, "target", "surefire-reports", "TEST-*.xml")):
        if os.path.getmtime(p) < since:
            continue
        try:
            artifact_path(p, mod_dir)
            root = ET.parse(p).getroot()
            if root.tag not in ("testsuite", "testsuites"):
                raise ValueError("expected testsuite")
            for suite in root.iter("testsuite"):
                cases = suite.findall("testcase")
                counters = {"tests": len(cases), **{
                    field: sum(tc.find(tag) is not None for tc in cases)
                    for field, tag in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped"))}}
                if any(field in suite.attrib and int(suite.get(field)) != count
                       for field, count in counters.items()):
                    raise ValueError("test suite counters contradict testcase nodes")
        except (OSError, ET.ParseError, ValueError) as e:
            rows.append(invalid_artifact("surefire", p, e))
            continue
        for tc in root.iter("testcase"):
            name = tc.get("name")
            if not tc.get("classname") or name is None or (not name and tc.find("error") is None):
                rows.append(invalid_artifact("surefire", p, ValueError("missing test identity")))
                continue
            st, msg, tr = "passed", "", ""
            retried = any(tc.find(tag) is not None for tag in
                          ("flakyFailure", "flakyError", "rerunFailure", "rerunError"))
            for tag, s in (("error", "broken"), ("flakyError", "broken"), ("rerunError", "broken"),
                           ("failure", "failed"), ("flakyFailure", "failed"), ("rerunFailure", "failed"),
                           ("skipped", "skipped")):
                el = tc.find(tag)
                if el is not None:
                    st = s
                    msg = el.get("message") or el.get("type") or ""
                    tr = el.text or ""
                    break
            meth, idx = surefire_key(name or "initializationError")
            rows.append({"src": "surefire", "file": p, "cls": tc.get("classname", ""),
                         "name": meth, "idx": idx, "status": st,
                         "message": msg, "trace": tr, "time": tc.get("time"), "ambiguous": retried})
    return rows


def parse_allure(mod_dir, since):
    res_dir = os.path.join(mod_dir, "target", "allure-results")
    rows, setup_fail, containers = [], {}, {}
    for p in glob.glob(os.path.join(res_dir, "*-container.json")):
        if os.path.getmtime(p) < since:
            continue
        try:
            artifact_path(p, mod_dir)
            with open(p) as stream:
                c = json.load(stream)
            children = c.get("children", [])
            if not isinstance(children, list) or any(not isinstance(ch, str) or not ch for ch in children):
                raise ValueError("invalid container children")
            for ch in children:
                containers.setdefault(ch, []).append(p)
            before, after = c.get("befores", []), c.get("afters", [])
            if not isinstance(before, list) or not isinstance(after, list):
                raise ValueError("invalid fixtures")
            for b in before + after:
                details = b.get("statusDetails", {})
                if not isinstance(details, dict):
                    raise ValueError("invalid fixture details")
                if b.get("status") in ("failed", "broken"):
                    for ch in children:
                        setup_fail.setdefault(ch, b)
        except (OSError, ValueError, TypeError, AttributeError) as e:
            rows.append(invalid_artifact("allure", p, e))
            continue
    for p in glob.glob(os.path.join(res_dir, "*-result.json")):
        if os.path.getmtime(p) < since:
            continue
        try:
            artifact_path(p, mod_dir)
            with open(p) as stream:
                r = json.load(stream)
            start = r.get("start")
            if type(start) not in (int, float) or not math.isfinite(start) or not 0 < start <= (time.time() + 1) * 1000:
                raise ValueError("missing/invalid result timestamp")
            if start / 1000.0 < since - 1:
                continue
            if not isinstance(r.get("uuid"), str) or not r["uuid"]:
                raise ValueError("missing result uuid")
            if r.get("status") not in ("passed", "failed", "broken", "skipped", "unknown"):
                raise ValueError("invalid result status")
            sd = r.get("statusDetails", {})
            if not isinstance(sd, dict) or not isinstance(r.get("labels", []), list) or not isinstance(r.get("links", []), list):
                raise ValueError("invalid result details/labels/links")
            labels = {lb["name"]: lb["value"] for lb in r.get("labels", [])}
            links = [ln.get("name") or ln.get("url") for ln in r.get("links", [])]
            parameters = r.get("parameters", [])
            if not isinstance(parameters, list):
                raise ValueError("invalid result parameters")
            unique_id = labels.get("junit.platform.uniqueid") or next(
                (p.get("value") for p in parameters if p.get("name") == "UniqueId"), "")
            invocation = re.search(r"\[test-template-invocation:#([1-9]\d*)\]", unique_id)
            full = r.get("fullName") or ""
            cls, _, meth = full.rpartition(".")
            cls = labels.get("testClass") or cls
            meth = meth or labels.get("testMethod") or r.get("name")
            if not isinstance(cls, str) or not cls or not isinstance(meth, str) or not meth:
                raise ValueError("missing test identity")
            if any(value is not None and not isinstance(value, str)
                   for value in (r.get("status"), sd.get("message"), sd.get("trace"))):
                raise ValueError("invalid result details")
            sf = setup_fail.get(r.get("uuid"))
            status = r["status"]
            if sf:
                status = sf["status"] if status in ("passed", "skipped", "unknown") else status
                if not sd.get("message"):
                    sd = sf.get("statusDetails", {})
            m = re.match(r"^\[(\d+)\]\s*(.*)$", r.get("name") or "")
            rows.append({"src": "allure", "file": p, "cls": cls, "name": meth,
                         "idx": invocation.group(1) if invocation else m.group(1) if m else None,
                         "display": m.group(2) if m else r.get("name"),
                         "status": status, "message": sd.get("message") or "",
                         "trace": sd.get("trace") or "", "links": links,
                         "setup": bool(sf), "container_files": containers.get(r["uuid"], [])})
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as e:
            rows.append(invalid_artifact("allure", p, e))
            continue
    return rows


def merge(sure, allure, mod):
    rank = {"broken": 4, "failed": 3, "unknown": 2, "skipped": 1, "passed": 0}
    out = {}
    for r in sure + allure:
        key = (r["cls"], r["name"], r.get("idx"))
        cur = out.setdefault(key, {"module": mod, "cls": r["cls"], "name": r["name"], "idx": r.get("idx"),
                                   "display": None, "surefire": None,
                                   "allure": None, "evidence": [], "ambiguous": False, "invalid": False})
        previous = cur[r["src"]]
        cur["ambiguous"] |= previous is not None or r.get("ambiguous", False)
        cur["invalid"] |= r.get("invalid", False)
        cur[r["src"]] = max((previous, r), key=lambda x: rank.get(x["status"], 2)) if previous else r
        if r.get("display") and r["display"] != r["name"]:
            cur["display"] = r["display"]
        cur["evidence"].append(r["file"])
        if r.get("setup_file"):
            cur["evidence"].append(r["setup_file"])
        cur["evidence"].extend(r.get("container_files", []))
    rows = []
    for cur in out.values():
        s, a = cur["surefire"], cur["allure"]
        sts = [x["status"] for x in (s, a) if x]
        cur["status"] = max(sts, key=lambda x: rank.get(x, 2))
        cur["disagree"] = bool(s and a and s["status"] != a["status"])
        src = next((x for x in (a, s) if x and x["status"] == cur["status"]), a or s)
        msg, trace = src["message"], src["trace"] or (s or {}).get("trace", "")
        in_setup = bool(a and a.get("setup")) or cur["name"] in ("", "initializationError") or \
            re.search(r"\b(BeforeAll|BeforeEach|beforeAll|beforeEach|setUp|setup|init)\b", first_test_frame(trace))
        if a and a.get("setup") and not msg:
            msg = a.get("setup_msg") or ""
        cur["class"] = "infra" if cur["invalid"] else classify(cur["status"], msg, trace, bool(in_setup))
        cur["cause"] = first_causal_line(msg, trace) if cur["status"] not in ("passed", "skipped") else ""
        cur["frame"] = first_test_frame(trace) if cur["class"] else ""
        cur["links"] = (a or {}).get("links") or []
        cur["evidence"] = sorted(set(cur["evidence"]))
        rows.append(cur)
    return sorted(rows, key=lambda r: (r["cls"], r["name"], int(r["idx"] or 0)))
