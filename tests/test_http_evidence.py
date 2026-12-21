import html
import json
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'assurance'))
from http_evidence import extract_http, verify_control


class HttpEvidenceTest(unittest.TestCase):
    def test_single_input_control(self):
        base = dict(method="POST", origin="http://example.test", path="/x", query_present=False,
                    request_body_present=True, request={"p": {"region": 0, "value": True}})
        changed = dict(base, request={"p": {"region": 0, "value": 1}})
        field = ["p", "value"]
        self.assertTrue(verify_control(base, changed, field))
        self.assertTrue(verify_control(dict(base, request={"p": {}}),
                                       dict(base, request={"p": {"value": None}}), field))
        for invalid in (base, dict(changed, path="/y"), dict(changed, query_present=True),
                        dict(changed, request={"p": {"region": 1, "value": 1}}),
                        dict(changed, request={"p": {"region": 0, "value": "[REDACTED]"}})):
            with self.assertRaises(ValueError):
                verify_control(base, invalid, field)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.items = []
        self.files = []
        self.row = {'evidence': self.files, 'status': 'passed'}

    def attach(self, name, text):
        f = self.root / (str(len(self.files)) + '.html')
        f.write_text(text)
        self.files.append(str(f))
        self.items.append({'name': name, 'source': f.name})

    def pair(self, path, request=None, response=None, method='POST', status=200):
        def body(value):
            return '' if value is ... else '<h4>Body</h4><div><pre>' + html.escape(json.dumps(value)) + '</pre></div>'
        self.attach('Request', '<div>' + method + ' to http://example.test' + path + '</div>' + body(request))
        self.attach('HTTP/1.1 %s OK' % status, '<div>Status code %s </div>' % status + body(response))

    def save(self):
        f = self.root / 'one-result.json'
        f.write_text(json.dumps({'status': 'passed', 'attachments': self.items}))
        if str(f) not in self.files:
            self.files.append(str(f))

    def test_empty_object_absent_and_null_are_distinct(self):
        for value in ({}, ..., None):
            self.pair("/x", value, {})
        self.save()
        pairs = [extract_http(self.row, "/x", expected_count=3, occurrence=i) for i in (1, 2, 3)]
        self.assertEqual([(p["request_body_present"], p["request"]) for p in pairs],
                         [(True, {}), (False, None), (True, None)])
        with self.assertRaises(ValueError):
            extract_http(self.row, "/x", expected_count=2, occurrence=1)

    def test_query_values_preserve_duplicates_and_blank(self):
        self.pair('/lookup?flag=true&x=1&x=2&empty=')
        self.save()
        pairs = [['x', '2'], ['empty', ''], ['flag', 'true'], ['x', '1']]
        call = extract_http(self.row, '/lookup', expected_query_pairs=pairs)
        self.assertNotIn('query_pairs', call)
        for wrong in (pairs[:-1], pairs + [pairs[0]], [['flag', 'false']], [['flag', True]],
                      [*pairs[:2], ['flag', 'false'], pairs[-1]], ['x'], {}):
            with self.assertRaises(ValueError):
                extract_http(self.row, '/lookup', expected_query_pairs=wrong)

    def test_query_key_multiplicity_and_pair_index(self):
        self.pair('/first?a=1')
        self.pair('/second?x=1&y=&x=2')
        self.save()
        self.assertEqual(extract_http(self.row, '/second', expected_query_keys=['x','x','y'])['http'], 200)
        for keys in (['x','y'], ['x','x'], ['a'], [], 'x'):
            with self.assertRaises(ValueError):
                extract_http(self.row, '/second', expected_query_keys=keys)

    def test_roles_and_null_absent_and_redaction(self):
        self.pair('/roles', {'responseBody': json.dumps({'roles': [{'role': {'name': 'b'}}, {'role': {'name': 'a'}}]})}, {'id': 1})
        self.pair('/endpoint?query=1', ..., {'token': 'secret', 'value': None})
        self.save()
        out = extract_http(self.row, '/endpoint', role_path='/roles')
        self.assertEqual(out['roles'], ['a', 'b'])
        self.assertIn('not verified', out['roles_binding'])
        self.assertFalse(out['request_body_present'])
        self.assertIsNone(out['response']['value'])
        self.assertEqual(out['response']['token'], '[REDACTED]')

    def test_ambiguity_occurrence_and_exact_path(self):
        self.pair('/api/1', None, None)
        self.pair('/api/1', None, None)
        self.save()
        with self.assertRaises(ValueError):
            extract_http(self.row, '/api/1')
        self.assertEqual(extract_http(self.row, '/api/1', occurrence=2)['http'], 200)
        with self.assertRaises(ValueError):
            extract_http(self.row, '/api')

    def test_truncation_missing_response_and_escape(self):
        self.pair('/api', None, None)
        self.save()
        Path(self.files[1]).write_text('<div>Status code 200 </div><h4>Body</h4><div><pre>{')
        with self.assertRaises(ValueError):
            extract_http(self.row, '/api')
        self.items[0]['source'] = '../outside'
        self.save()
        with self.assertRaises(ValueError):
            extract_http(self.row, '/api')

    def test_multiple_or_failed_sso_variants_are_not_proof(self):
        role = {'responseBody': json.dumps({'roles': [{'role': {'name': 'a'}}]})}
        self.pair('/roles', role, {}, status=500)
        self.pair('/api', {}, {})
        self.save()
        with self.assertRaises(ValueError):
            extract_http(self.row, '/api', role_path='/roles')
        self.items.clear()
        self.pair('/roles', role, {})
        self.pair('/roles', role, {})
        self.pair('/api', {}, {})
        self.save()
        with self.assertRaises(ValueError):
            extract_http(self.row, '/api', role_path='/roles')


    def test_binding(self):
        source = dict(method="POST", path="/setup", pointer="/response/items/0/id")
        template = "/subscriptions/{subscriptionId}/bulk"
        for setup, target, ok in [
                ([7], [7, 8, 7], True), ([7], [8, 8], False), ([7, 7], [7, 7], False),
                ([True], [1, 1], False), (["7"], [7, 7], False), ([], [7, 7], False),
                ([0], [0, 0], False), ([7], [7], False)]:
            with self.subTest(setup=setup, target=target):
                f = HttpEvidenceTest()
                f.setUp()
                self.addCleanup(f.doCleanups)
                for value in setup:
                    f.pair("/setup", {}, {"items": [{"id": value}]})
                for i, n in enumerate(target):
                    f.pair(f"/subscriptions/{n}/bulk", {}, {"i": i})
                f.save()
                kwargs = dict(origin="http://example.test", method="POST", occurrence=2, path_from=source)
                if ok:
                    self.assertEqual(extract_http(f.row, template, **kwargs)["response"], {"i": 2})
                else:
                    with self.assertRaises(ValueError):
                        extract_http(f.row, template, **kwargs)

    def test_order_status_and_origin(self):
        f = self
        f.pair("/a/1", {}, {})
        f.pair("/setup", {}, {"id": 1}, status=400)
        f.pair("/a/1", {}, {})
        f.pair("/setup", {}, {"id": 1})
        f.save()
        for index in (1, 2):
            with self.assertRaises(ValueError):
                extract_http(f.row, "/a/{id}", origin="http://example.test", method="POST", occurrence=2,
                             path_from=dict(method="POST", path="/setup", pointer="/response/id", occurrence=index))


    def test_reused_setup_binding(self):
        from test_run_review import fixture, make, SERVICE, observations, assess, freeze
        self.pair("/setup", {}, {"id": 5})
        self.pair("/bulk/5", {}, {})
        self.save()
        task, scenario, call, report, _ = fixture()
        report["rows"][0].update(self.row)
        source = dict(method="POST", path="/setup", pointer="/response/id")
        task["sources"][0]["precondition"] = scenario["fixture"] = "no roles needed"
        task["stand"]["host"] = "example.test"
        def check(name, path):
            expected = dict(method="POST", path=path, origin="http://example.test:80",
                            request={}, response={}, http=200)
            item = dict(id=name, expected=expected, contrary="wrong result", route_basis="test route")
            if "{" in path:
                item["path_from"] = source
            return item
        for file in self.files:
            path = Path(file)
            if path.suffix == ".html":
                path.write_text(path.read_text().replace("example.test/", "example.test:80/"))
        for alias in ("/bulk/{other}", "/bulk/5"):
            scenario["calls"] = [check("a", "/bulk/{id}"), check("b", alias)]
            plan = make(task)
            obs, _ = observations(plan, report, SERVICE)
            result = assess(dict(obs, plan=plan, frozen=freeze(plan)))
            self.assertEqual(result["problems"], ["reused_http_exchange:b"])
            self.assertEqual(result["outcome"], "unknown")


if __name__ == '__main__':
    unittest.main()
