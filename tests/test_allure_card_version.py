"""card_version.py: version marker of an Allure card from its edit log. Fixtures only, no network."""
import contextlib
import io
import json
import unittest
from unittest import mock

from helpers import load

card = load("card_version", "scripts/card_version.py")

T0 = 1783382400000  # 2026-07-07T00:00:00Z
ROWS = [
    {"id": 903, "timestamp": T0 + 2000, "username": "Analyst.Name", "actionType": "update",
     "data": [{"type": "test_case_scenario", "diff": {"scenario": {"oldValue": "a", "newValue": "b"}}}]},
    {"id": 902, "timestamp": T0 + 1000, "username": "Analyst.Name", "actionType": "update",
     "data": [{"type": "test_case", "diff": {"description": {}, "name": {}}}]},
    {"id": 901, "timestamp": T0, "username": "Analyst.Name", "actionType": "create", "data": [{"type": "test_case"}]},
]


class CardVersionTest(unittest.TestCase):
    def test_marker_is_the_newest_edit_without_diff_bodies(self):
        out = card.version(ROWS[:1], 870745)
        self.assertEqual(out, {"case_id": 870745, "change_id": 903, "date": "2026-07-07T00:00:02Z",
                               "user": "Analyst.Name", "action": "update", "fields": ["scenario"]})

    def test_known_marker_unchanged(self):
        out = card.version(ROWS, 1, known=903)
        self.assertFalse(out["changed"])
        self.assertFalse(out["scenario_changed"])
        self.assertEqual(out["newer"], [])

    def test_edits_after_the_known_marker_are_listed(self):
        out = card.version(ROWS, 1, known=901)
        self.assertTrue(out["changed"])
        self.assertTrue(out["scenario_changed"])
        self.assertEqual([c["change_id"] for c in out["newer"]], [903, 902])
        out = card.version(ROWS[1:], 1, known=901)
        self.assertTrue(out["changed"])
        self.assertFalse(out["scenario_changed"])
        self.assertEqual(out["newer"][0]["fields"], ["description", "name"])

    def test_marker_outside_the_window_asks_for_a_full_reread(self):
        out = card.version(ROWS, 1, known=5)
        self.assertTrue(out["changed"] and out["scenario_changed"])
        self.assertIn("reread", out["warnings"][0])

    def test_card_without_edit_log(self):
        out = card.version([], 1)
        self.assertIsNone(out["change_id"])
        self.assertEqual(out["fields"], [])

    def run_main(self, argv, rows=ROWS, error=None):
        buf, err = io.StringIO(), io.StringIO()
        with mock.patch.object(card, "fetch", side_effect=error, return_value=rows) as fetch, \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = card.main(argv)
        return code, buf.getvalue(), err.getvalue(), fetch

    def test_exit_codes_and_request_size(self):
        code, out, _, fetch = self.run_main(["870745"], rows=ROWS[:1])
        self.assertEqual((code, json.loads(out)["change_id"]), (0, 903))
        fetch.assert_called_once_with(870745, 1)
        code, _, _, fetch = self.run_main(["870745", "901"])
        self.assertEqual(code, 1)
        fetch.assert_called_once_with(870745, card.LOOKBACK)
        self.assertEqual(self.run_main(["870745", "903"])[0], 0)
        self.assertEqual(self.run_main(["abc"])[0], 2)
        self.assertEqual(self.run_main([])[0], 2)

    def test_errors_do_not_echo_the_message(self):
        code, out, err, _ = self.run_main(["1"], error=RuntimeError("https://host/?token=SECRET"))
        self.assertEqual((code, out), (2, ""))
        self.assertNotIn("SECRET", err)
        self.assertIn("RuntimeError", err)

    def test_fetch_exchanges_the_token_and_reads_only_the_audit_route(self):
        calls = []

        def fake(url, token="", form=None):
            calls.append((url, token, form))
            return {"access_token": "T"} if form else {"content": ROWS[:1]}

        cfg = {"ALLURE_TESTOPS_URL": "https://allure.example/", "ALLURE_TOKEN": "K"}
        with mock.patch.object(card, "env", return_value=cfg), mock.patch.object(card, "call", side_effect=fake):
            rows = card.fetch(7, 1)
        self.assertEqual(rows, ROWS[:1])
        self.assertEqual(calls[0], ("https://allure.example/api/uaa/oauth/token", "",
                                    {"grant_type": "apitoken", "scope": "openid", "token": "K"}))
        self.assertEqual(calls[1][:2], ("https://allure.example/api/rs/testcase/audit?testCaseId=7&size=1&sort=timestamp%2Cdesc", "T"))


if __name__ == "__main__":
    unittest.main()
