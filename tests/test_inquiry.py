"""Single-change decisions and integration with captured HTTP data and frozen forecasts."""
import json
import sqlite3
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from test_run_review import fixture, make, observations, SERVICE
from decisions import assess, freeze, investigate, preflight
from review import review


def example():
    t, _, _, report, response = fixture()
    t["review"].update(
        inquiry=dict(claim="Can this role edit?", source="fs", kind="rule", compatible=["healthy"]),
        causes=["product", "setup", "healthy"],
        checks=[
            dict(id="access", cost=1, observe={"case":"7/1", "field":"/response/items/0/access"},
                 outcomes=dict(product="DENIED", setup="DENIED", healthy="ALLOWED")),
            dict(id="compare-role", cost=2, procedure="Read actual role assignment", outcomes=dict(product="correct", setup="missing", healthy="correct")),
            dict(id="repeat", cost=1, procedure="Repeat same call", outcomes=dict(product=200, setup=200, healthy=200)),
        ])
    return t, report, response


def packet():
    t, report, http = example()
    plan = make(t)
    with patch("run_review.extract_http", return_value=http):
        evidence, _ = observations(plan, report, SERVICE)
    return dict(plan=plan, frozen=freeze(plan), **evidence)


class Inquiry(TestCase):
    def test_actual_http_binding(self):
        p = packet()
        self.assertEqual(preflight(p["plan"])["next_check"]["id"], "access")
        r = assess(p)
        self.assertEqual(r["diagnosis"]["remaining"], ["healthy"])
        self.assertIsNone(r["next_check"])
        self.assertFalse(r["external_authority"])
        p["rows"][0]["actual"]["/response/items/0/access"] = "DENIED"
        r = assess(p)
        self.assertEqual(r["outcome"], "fail")
        self.assertEqual(r["diagnosis"]["refuted_by"], {"healthy":["access"]})
        self.assertEqual(r["next_check"]["id"], "compare-role")
        self.assertEqual(r["next_check"]["bits"], 1)

    def test_unmodeled_result_is_not_proof(self):
        p = packet()
        p["rows"][0]["actual"]["/response/items/0/access"] = "DEFERRED"
        r = assess(p)
        self.assertEqual((r["outcome"],r["diagnosis"]["state"]), ("unknown","revise_hypotheses"))
        self.assertIsNone(r["next_check"])
        self.assertTrue(r["differences"])

    def test_rule_is_not_implied_by_a_prediction(self):
        p = packet()
        p["plan"]["inquiry"]["kind"] = "hypothesis"
        p["frozen"] = freeze(p["plan"])
        self.assertIn("unverified_claim", assess(p)["problems"])
        self.assertEqual(assess(p)["outcome"], "unknown")

    def test_missing_is_not_null(self):
        p = packet()
        del p["rows"][0]["actual"]["/response/items/0/access"]
        self.assertIsNone(assess(p)["diagnosis"])
        self.assertIsNone(assess(p)["next_check"])

    def test_stale_evidence_does_not_refute(self):
        for key in ("before","after","frozen"):
            p = packet()
            p[key] = "changed"
            self.assertIsNone(assess(p)["diagnosis"])

    def test_invalid_binding(self):
        for bad in ({"case":"7/2","field":"http"}, {"case":"7/1","field":"inferred"},
                    {"case":"7/1","field":"http","value":200}, None):
            p = packet()["plan"]
            p["checks"][0]["observe"] = bad
            self.assertFalse(preflight(p)["ready"])

    def test_duplicate_measurement(self):
        p = packet()["plan"]
        p["checks"][1]["observe"] = p["checks"][0]["observe"]
        self.assertFalse(preflight(p)["ready"])

    def test_incomplete_forecast(self):
        p = packet()["plan"]
        del p["checks"][1]["outcomes"]["product"]
        self.assertFalse(preflight(p)["ready"])

    def test_observational_equivalence(self):
        p = packet()["plan"]
        p["checks"] = p["checks"][:1]
        r = investigate(p, {"access":"DENIED"})
        self.assertEqual(r["state"],"indistinguishable")
        self.assertIsNone(r["next_check"])

    def test_type_and_null(self):
        signals = {"boolean":True, "integer":1, "string":"1", "null":None}
        p = dict(causes=list(signals),checks=[dict(id="x",cost=1,outcomes=signals)])
        for k, v in signals.items():
            self.assertEqual(investigate(p, {"x":v})["remaining"],[k])
        self.assertEqual(investigate(p,{})["next_check"]["bits"],2)

    def test_ties_and_cost(self):
        p = packet()["plan"]
        p["checks"][1]["cost"] = 1
        p["checks"].reverse()
        self.assertEqual(investigate(p,{})["next_check"]["id"],"access")
        for invalid in (False,0,-1,float('inf')):
            p["checks"][1]["cost"] = invalid
            self.assertFalse(preflight(p)["ready"])

    def test_journal_rejects_rewriting_forecast(self):
        p = packet()
        with closing(sqlite3.connect(":memory:")) as db:
            data = dict(plan=p["plan"], probability=0.5)
            forecast = review(db,"k","forecast",data)
            self.assertEqual(forecast["frozen"], p["frozen"])
            with self.assertRaises(sqlite3.IntegrityError):
                review(db,"k","forecast",data)
            result = review(db,"k","observe",{k:p[k] for k in ("rows","before","after")})
            self.assertEqual(result["diagnosis"]["remaining"],["healthy"])
            self.assertEqual(json.loads(db.execute("SELECT assessment FROM observation").fetchone()[0]),result)

    def test_cannot_pass_only_a_control(self):
        p = packet()["plan"]
        p["checks"][0]["outcomes"] = dict.fromkeys(p["causes"],"ALLOWED")
        self.assertFalse(preflight(p)["ready"])

    def test_violation_cannot_predict_every_expected_value(self):
        p = packet()["plan"]
        p["checks"][0]["outcomes"]["product"] = "ALLOWED"
        self.assertFalse(preflight(p)["ready"])

    def test_followup_needs_an_action(self):
        p = packet()["plan"]
        del p["checks"][1]["procedure"]
        self.assertFalse(preflight(p)["ready"])

    def test_hypothesis_drift_cannot_be_accepted(self):
        p = packet()
        p["plan"]["inquiry"]["claim"] = "A different claim"
        self.assertEqual(assess(p)["problems"], ["forecast_changed"])
