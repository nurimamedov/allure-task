"""Single-fault replays of the scoped HTTP workflow with synthetic values only."""
from pathlib import Path
from unittest.mock import patch
import copy
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assurance"))
from run_review import build_plan, observations, check_prospective
from review import review
from replay import replay
from decisions import assess, preflight, freeze

ROLE = "OAPI:v1:Product:Manage"
ORIGIN = "http://mock.example:16180"
SERVICE = "billing/catalog"


def fixture():
    sso = "http://mock.example:47555"
    inputs = dict(origin=ORIGIN, role_origin=sso, http=200, method="POST", path="/bulk")
    expected = dict(inputs, **{"/request/actions": ["EDIT"], "/response/items/0/access": "ALLOWED",
                              "/response/items/0/reason": None})
    call = dict(id="7/1", expected=expected, role_path="/variants", role_scope="setup",
                route_basis="gateway only", contrary="restricted", sizes={"/response/items": 1},
                same={"/response/items/0/id": "/request/ids/0"})
    fixture = "user1 " + ROLE + "."
    scenario = dict(module="tests", selector="Foo#check", case="1", calls=[call],
                    sources=["case", "api", "fs"], fixture=fixture)
    sources = [
        dict(id="case", kind="allure", changeId=42, precondition=fixture, url="https://example/test-cases/7", quote="edit"),
        dict(id="api", kind="yaml", sha="a"*40, ref="develop/1.21.0", quote="POST /bulk"),
        dict(id="fs", kind="confluence", revision=5, quote="CHANGE"),
    ]
    version = dict(commit="aabbccd", version="1.21.0")
    task = dict(review=dict(service=SERVICE, causes=["setup", "product"], checks=[
        dict(id="compare", cost=1, outcomes=dict(setup="role", product="value"))]),
        stand=dict(expected_services={SERVICE: version}, host="mock.example"), cases=[dict(id=7, scenarios=[scenario])],
        excluded=[], function=dict(code="CATALOG"), target={"billing": "1.21.0"}, sources=sources)
    report = dict(rows=[dict(module="tests", cls="Foo", name="check", status="passed")],
                  meta=dict(service_comparison={SERVICE: dict(before=version, after=version)}))
    http = dict(inputs, pair_index=0, request=dict(actions=["EDIT"], ids=[2]),
                response=dict(items=[dict(id=2, access="ALLOWED", reason=None)]),
                request_body_present=True, response_body_present=True, query_present=False,
                roles=[ROLE], roles_binding="configuration only")
    return task, scenario, call, report, http


def make(t):
    return build_plan(t, t["cases"], {"fingerprint": "snapshot"})


def evaluate(plan, report, http):
    with patch("run_review.extract_http", return_value=http):
        obs, _ = observations(plan, report, SERVICE)
    return assess(dict(obs, plan=plan, frozen=freeze(plan)))["outcome"]


class RunReview(unittest.TestCase):
    def test_prospective_run_boundaries(self):
        at = "2020-01-01T00:00:00.000001+00:00"
        meta = dict(started_at="2020-01-01T00:00:00.000002+00:00", config_restored=True,
                    ips=["127.0.0.1"], ips_after=["127.0.0.1"])
        check_prospective(meta, at)
        for patch_data in (dict(started_at=at), dict(started_at=None), dict(config_restored=False),
                           dict(started_at="2099-01-01T00:00:00Z"), dict(ips_after=["127.0.0.2"]),
                           dict(ips_after=None), dict(started_at="2020-01-01T02:00:00")):
            with self.assertRaises(ValueError):
                check_prospective({**meta, **patch_data}, at)

    def test_observed_fields(self):
        t, _, _, r, h = fixture()
        p = make(t)
        self.assertEqual(evaluate(p,r,h), "pass")
        for k,v in (("http", 404), ("roles", [ROLE, "other"]), ("role_origin", ORIGIN),
                    ("method","GET"), ("path","/public"), ("query_present",True), ("origin","https://mock.example:16180")):
            self.assertEqual(evaluate(p,r,dict(h,**{k:v})), "fail", k)
        h["response"]["items"][0]["id"] = "2"
        self.assertEqual(evaluate(p,r,h),"fail")
        h["response"]["items"][0]["id"] = 2
        h["response"]["items"] *= 2
        self.assertEqual(evaluate(p,r,h),"fail")

    def test_missing_is_not_null_and_status_is_not_enough(self):
        t, _, _, r, h = fixture()
        p = make(t)
        del h["response"]["items"][0]["reason"]
        self.assertEqual(evaluate(p,r,h),"unknown")
        h["response"]["items"][0]["reason"] = None
        r["rows"][0]["status"] = "failed"
        self.assertEqual(evaluate(p,r,h),"fail")

    def test_preconditions_and_binding(self):
        t, sc, call, r, h = fixture()
        call["role_scope"] = "effective"
        self.assertEqual(evaluate(make(t),r,h),"unknown")
        for k in ("role_path", "role_scope", "route_basis"):
            original = call.pop(k)
            with self.assertRaises(ValueError):
                make(t)
            call[k] = original
        sc["fixture"] = "none"
        with self.assertRaises(ValueError):
            make(t)

    def test_ambiguous_coverage(self):
        t, sc, call, _, _ = fixture()
        sc["calls"].append(dict(call,id="second"))
        with self.assertRaises(ValueError):
            make(t)
        for n, item in enumerate(sc["calls"],1):
            item["occurrence"] = n
        self.assertEqual(len(make(t)["scope"]),2)
        t["sources"][1]["sha"] = "short"
        with self.assertRaises(ValueError):
            make(t)

    def test_no_hidden_roles_or_copy_of_expected(self):
        p = make(fixture()[0])
        self.assertTrue(preflight(p)["ready"])
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for k in ("method","roles","origin","path","http","role_origin"):
            q = copy.deepcopy(p)
            q["scope"][0]["expected"].pop(k)
            self.assertFalse(preflight(q)["ready"], k)
            with self.assertRaises(ValueError):
                review(db,"bad","forecast",dict(plan=q,probability=.5))
        self.assertFalse(assess(dict(plan=p,phase="preflight",rows=[]))["ready"])

    def test_unplanned_role_in_observation(self):
        t, _, _, r, h = fixture()
        p = make(t)
        with patch("run_review.extract_http",return_value=h):
            data, _ = observations(p,r,SERVICE)
        data["rows"][0]["roles"] = ["extra"]
        self.assertEqual(assess(dict(data,plan=p,frozen=freeze(p)))["outcome"],"unknown")

    def test_replay_requires_matching_plan(self):
        from collections import Counter
        from replay import check_plan
        rows = [dict(module="m", cls="example.Test", name=n) for n in ["first", "second"]]
        for selectors, valid in [(["example.Test#first+second"], True), (["example.Test"], True),
                                 (["example.Test#first"], False), (["example.Test#first+missing"], False),
                                 (["example.Test#"], False), ([], False), (None, False)]:
            with self.subTest(selectors=selectors):
                problems = Counter()
                check_plan({"m": selectors}, rows, problems)
                self.assertEqual(not problems, valid)

    def test_replay_recomputes_context(self):
        from collections import Counter
        from replay import check_context
        source = dict(repository="tests", head="123abcd", fingerprint="base")
        svc = dict(commit="123abcd", version="1.21")
        meta = dict(host="test", source=source, source_after=dict(source), source_stable=True,
                    service_before={"svc": svc}, service_after={"svc": svc}, config_restored=True,
                    service_comparison={"svc": dict(before=svc, after=svc, status="stable")},
                    ips=["127.0.0.1"], ips_after=["127.0.0.1"], exit_code=0)
        for delta in ({}, {"service_after": {}}, {"source_after": dict(source, fingerprint="edited")},
                      {"service_before": {"svc": dict(svc, commit="aaaaaaa")}}, {"config_restored": 1},
                      {"ips_after": []}, {"exit_code": False}):
            problems = Counter()
            check_context(dict(meta, **delta), [{"status": "passed"}], problems)
            self.assertEqual(bool(problems), bool(delta), delta)

    def test_original_artifacts_override_report(self):
        with tempfile.TemporaryDirectory() as root:
            folder=Path(root)/"evidence"/"tests"
            folder.mkdir(parents=True)
            row=dict(module="tests",cls="A",name="test",status="passed",links=[],evidence=[])
            original=dict(row,status="broken",allure=True,surefire=True)
            with patch("replay.runner.merge",return_value=[original]):
                result=replay(dict(rows=[row]),root)
                (folder.parent / "omitted").mkdir()
                incomplete = replay(dict(rows=[original]), root)
                self.assertEqual(incomplete["problems"], {"module_coverage": 1, "missing_context": 1, "plan_modules": 1})
            self.assertEqual(result["problems"],{"status":1,"missing_context":1,"plan_modules":1})
            self.assertFalse(result["archive_consistent"])

    def test_setup_contract(self):
        task, _, call, _, _ = fixture()
        call["expected"]["path"] = "/subscriptions/{id}/bulk"
        for bad in (None, {}, dict(method="POST", path="/setup", pointer="/request/id"),
                    dict(method="POST", path="/{id}", pointer="/response/id")):
            call["path_from"] = bad
            with self.assertRaisesRegex(ValueError, "path_from"):
                make(task)
        call["path_from"] = dict(method="POST", path="/setup", pointer="/response/id")
        self.assertEqual(make(task)["scope"][0]["path_from"], call["path_from"])

    def test_parameter_contrast(self):
        task, sc, call, report, http = fixture()
        sc["parameter"] = 2
        other = copy.deepcopy(sc)
        other.update(case="3", parameter=3)
        task["cases"][0]["scenarios"].append(other)
        second = other["calls"][0]
        second["id"] = "7/3"
        report["rows"] = [dict(report["rows"][0], idx=i) for i in (2, 3)]
        with self.assertRaisesRegex(ValueError, "indistinguishable"):
            make(task)
        second["same_request_reason"] = "different initial state"
        self.assertEqual(evaluate(make(task), report, http), "pass")
        del second["same_request_reason"]
        call["expected"]["/request/selection"] = {"codes": []}
        second["expected"]["/request/selection"] = {}
        plan = make(task)
        http["request"]["selection"] = {}
        self.assertEqual(evaluate(plan, report, http), "unknown")
        for call in (call, second):
            call["expected"]["path"] = "/bulk/{id}"
            call["path_from"] = dict(path="/setup", method="POST", pointer="/response/id")
        dynamic = make(task)
        with patch("run_review.extract_http", side_effect=[dict(http, path="/bulk/5"), dict(http, path="/bulk/6")]):
            obs, _ = observations(dynamic, report, SERVICE)
        self.assertIn("duplicate_request:7/3", assess(dict(obs, plan=dynamic, frozen=freeze(dynamic)))["problems"])
        control = copy.deepcopy(http)
        control["request"]["selection"] = {"codes": []}
        with patch("run_review.extract_http", side_effect=[control, http]):
            obs, _ = observations(plan, report, SERVICE)
        self.assertEqual(assess(dict(obs, plan=plan, frozen=freeze(plan)))["outcome"], "pass")

    def test_presence_requires_parent_and_distinguishes_null(self):
        t, _, call, r, h = fixture()
        call["presence"] = {"/request/selection/codes": False, "/response/items/0/reason": True}
        self.assertEqual(evaluate(make(t), r, h), "unknown")
        for selection, expected in [({}, "pass"), (None, "unknown"), ({"codes": None}, "fail"),
                                    ({"codes": []}, "fail")]:
            h["request"]["selection"] = selection
            self.assertEqual(evaluate(make(t), r, h), expected)

    def test_http_gaps(self):
        t, _, _, r, h = fixture()
        p = make(t)
        for response, code in [(None, "missing_http_evidence"), ({"items": []}, "missing_array_element"),
                               ({"items": [{}]}, "missing_http_field")]:
            with patch("run_review.extract_http", return_value=dict(h, response=response),
                       side_effect=ValueError if response is None else None):
                obs, _ = observations(p, r, SERVICE)
            self.assertIn(code + ":7/1", assess(dict(obs, plan=p, frozen=freeze(p)))["problems"])
