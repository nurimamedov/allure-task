"""Read saved Allure HTTP pairs; no network access or header output.

SSO roles describe a successful mock configuration. Unless separately verified,
this does not prove that the selected request used that configuration.
"""
import html
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

_SECRET = re.compile(r'(?:token|authorization|password|secret|cookie)', re.I)
_BODY = re.compile(r'<h4>Body</h4>\s*<div>\s*<pre\b[^>]*>(.*?)</pre>\s*</div>', re.S | re.I)


def _clean(value):
    if isinstance(value, dict):
        return {k: ('[REDACTED]' if _SECRET.search(str(k)) else _clean(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, str):
        try:
            nested = json.loads(value)
        except (ValueError, TypeError):
            return value
        if isinstance(nested, (dict, list)):
            if _clean(nested) != nested:
                return "[REDACTED]"
    return value


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _body(raw):
    match = _BODY.search(raw)
    if not match:
        if re.search(r'<h4>\s*Body\s*</h4>', raw, re.I):
            raise ValueError('incomplete body')
        return None, False
    value = html.unescape(match.group(1)).strip()
    try:
        return json.loads(value, object_pairs_hook=_unique), True
    except ValueError:
        if value.startswith(('{', '[', '"')):
            raise ValueError('invalid or truncated JSON body') from None
        return value, True


def _attachments(node):
    if not isinstance(node, dict):
        raise ValueError('invalid result node')
    yield from node.get('attachments', [])
    for child in node.get('steps', []):
        yield from _attachments(child)


def _read(item, key):
    if not key.startswith("/"):
        return item[key]
    for token in key[1:].split("/"):
        name = token.replace("~1", "/").replace("~0", "~")
        if isinstance(item, list) and re.fullmatch(r"0|[1-9]\d*", name):
            item = item[int(name)]
        elif isinstance(item, dict):
            item = item[name]
        else:
            raise KeyError("missing pointer")
    return item


def validate_path(path, source):
    if not isinstance(path, str) or not path.startswith("/") or re.search(r"[?#\s]", path):
        raise ValueError("invalid HTTP path")
    if source is None:
        if "{" in path or "}" in path:
            raise ValueError("unbound path parameter")
        return
    if (not isinstance(source, dict) or set(source) - {"method", "path", "pointer", "occurrence"}
            or not re.fullmatch(r"[A-Z]+", source.get("method", ""))
            or not re.fullmatch(r"/response/(?:[^~/]|~[01])+(?:/(?:[^~/]|~[01])+)*", source.get("pointer", ""))
            or type(source.get("occurrence", 1)) is not int or source.get("occurrence", 1) < 1
            or not re.fullmatch(r"[^{}]*/[{][a-zA-Z_][a-zA-Z_0-9]*[}](?:/[^{}]*)?", path)):
        raise ValueError("invalid setup binding")
    validate_path(source.get("path"), None)


def _select(matches, occurrence):
    if not matches or (occurrence is None and len(matches) != 1) or (occurrence is not None and occurrence > len(matches)):
        raise ValueError("missing or ambiguous HTTP match")
    return matches[(occurrence or 1) - 1]


def extract_http(row, path, *, method=None, occurrence=None, role_path=None, expected_query_keys=None, expected_count=None, expected_query_pairs=None,
                 path_from=None, origin=None):
    """Extract an exact URL path. occurrence is one-based, after method filtering."""
    validate_path(path, path_from)
    if method is not None and (not isinstance(method, str) or not re.fullmatch(r'[A-Z]+', method)):
        raise ValueError('invalid method')
    if occurrence is not None and (type(occurrence) is not int or occurrence < 1):
        raise ValueError('occurrence must be a positive integer')
    if any(row.get(k) for k in ('invalid', 'ambiguous', 'disagree')):
        raise ValueError('ambiguous or invalid result row')
    evidence = row.get('evidence')
    if not isinstance(evidence, list):
        raise ValueError('missing evidence')
    try:
        files = [Path(p).resolve(strict=True) for p in evidence]
    except (OSError, TypeError):
        raise ValueError('missing evidence file') from None
    results = [p for p in files if p.name.endswith('-result.json')]
    if len(results) != 1:
        raise ValueError('expected one result')
    result = results[0]
    data = json.loads(result.read_text(encoding='utf-8'))
    if row.get('status') is not None and data.get('status') != row['status']:
        raise ValueError('result status differs')
    available = set(files)
    pairs, pending = [], None
    query_pairs = []
    for attachment in _attachments(data):
        name = attachment.get('name', '')
        if name != 'Request' and not name.startswith('HTTP/'):
            continue
        source = attachment.get('source')
        if not isinstance(source, str) or Path(source).is_absolute():
            raise ValueError('invalid attachment source')
        try:
            file = (result.parent / source).resolve(strict=True)
        except OSError:
            raise ValueError('missing attachment') from None
        if not file.is_relative_to(result.parent) or file not in available or not file.is_file():
            raise ValueError('attachment outside evidence')
        raw = file.read_text(encoding='utf-8')
        if name == 'Request':
            if pending is not None:
                raise ValueError('request without response')
            m = re.search(r'<div>\s*([A-Z]+)\s+to\s+(https?://[^\s<]+)\s*</div>', raw)
            if not m:
                raise ValueError('invalid request attachment')
            url = urlsplit(html.unescape(m.group(2)))
            body, present = _body(raw)
            if not url.hostname or url.username is not None or url.fragment:
                raise ValueError('invalid request origin')
            query_pairs.append(parse_qsl(url.query, keep_blank_values=True))
            pending = dict(path=url.path or '/', method=m.group(1), request=body, request_body_present=present,
                           origin=url.scheme + "://" + url.netloc.lower(), query_present=bool(url.query))
        else:
            m = re.fullmatch(r'HTTP/\S+\s+(\d{3})(?:\s+.*)?', name)
            status = re.search(r'<div>\s*Status code\s+(\d{3})\s*</div>', raw)
            if pending is None or not m or not status or m.group(1) != status.group(1):
                raise ValueError('unpaired or inconsistent response')
            body, present = _body(raw)
            pending.update(http=int(m.group(1)), response=body, response_body_present=present)
            pairs.append(pending)
            pending = None
    if pending is not None:
        raise ValueError('request without response')
    def matches_for(route, verb):
        return [(i, p) for i, p in enumerate(pairs) if p["path"] == route
                and (verb is None or p["method"] == verb) and (origin is None or p["origin"] == origin)]

    setup_index = -1
    if path_from is not None:
        if not origin or not method:
            raise ValueError("setup binding needs origin and method")
        setup_index, setup = _select(matches_for(path_from["path"], path_from["method"]), path_from.get("occurrence"))
        if setup["query_present"] or not 200 <= setup["http"] < 300:
            raise ValueError("invalid setup response")
        try:
            number = _read(_clean(setup), path_from["pointer"])
        except (KeyError, IndexError):
            raise ValueError("missing setup ID") from None
        if type(number) is not int or number <= 0:
            raise ValueError("expected positive integer setup ID")
        path = re.sub(r"[{][^{}]+[}]", str(number), path)
    matches = matches_for(path, method)
    if expected_count is not None and (type(expected_count) is not int or expected_count != len(matches)):
        raise ValueError('unexpected number of HTTP calls')
    index, selected = _select(matches, occurrence)
    if index <= setup_index:
        raise ValueError("setup must precede the selected request")
    if expected_query_keys is not None:
        if (not isinstance(expected_query_keys, list)
                or any(not isinstance(key, str) or not key for key in expected_query_keys)
                or sorted(expected_query_keys) != sorted(k for k, _ in query_pairs[index])):
            raise ValueError('unexpected query parameters')
    if expected_query_pairs is not None:
        if (not isinstance(expected_query_pairs, list)
                or any(not isinstance(pair, list) or len(pair) != 2
                       or not all(isinstance(v, str) for v in pair) or not pair[0]
                       for pair in expected_query_pairs)
                or sorted(map(tuple, expected_query_pairs)) != sorted(query_pairs[index])):
            raise ValueError('unexpected query parameter values')
    result = _clean(selected)
    result["pair_index"] = index
    if role_path is not None:
        if not isinstance(role_path, str) or not role_path.startswith('/') or '?' in role_path or '#' in role_path:
            raise ValueError('invalid role path')
        candidates = []
        for item in pairs[:index]:
            req = item['request']
            if item['path'] != role_path or item['method'] != 'POST' or not isinstance(req, dict) or 'responseBody' not in req:
                continue
            if not 200 <= item['http'] < 300:
                continue
            try:
                body = json.loads(req['responseBody'], object_pairs_hook=_unique) if isinstance(req['responseBody'], str) else req['responseBody']
                roles = body['roles']
                names = [r['role']['name'] for r in roles]
                if not isinstance(roles, list) or not all(isinstance(n, str) and n for n in names):
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                raise ValueError('invalid SSO roles') from None
            candidates.append((names, item.get('response'), item['origin']))
        if len(candidates) != 1:
            raise ValueError('missing or ambiguous SSO variant')
        names, creation, result['role_origin'] = candidates[0]
        if isinstance(creation, dict) and 'id' in creation:
            for item in pairs[:index]:
                request = item['request']
                if (item['path'] == role_path and 200 <= item['http'] < 300
                        and isinstance(request, dict) and isinstance(request.get('listVariantIds'), list)
                        and creation['id'] in request['listVariantIds']):
                    raise ValueError('SSO variant removed before request')
        result['roles'] = sorted(names)
        result['roles_binding'] = 'SSO configuration observed; request binding not verified'
    return result


def verify_control(control, variant, field):
    """Check one JSON object field in two extracted requests. Does not prove equal DB state."""
    if not isinstance(field, (tuple, list)) or not field or not all(isinstance(k, str) and k for k in field):
        raise ValueError('expected a non-empty field path')
    def encode(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    def normalized(call):
        if not isinstance(call, dict) or not all(call.get(k) for k in ('method', 'origin', 'path')):
            raise ValueError('unknown endpoint')
        if call.get('query_present') is not False or call.get('request_body_present') is not True:
            raise ValueError('unknown query or missing body')
        body = encode(call.get('request'))
        if '[REDACTED]' in body:
            raise ValueError('incomplete request')
        obj = parent = json.loads(body)
        for key in field[:-1]:
            if not isinstance(parent, dict) or key not in parent:
                raise ValueError('missing parent')
            parent = parent[key]
        if not isinstance(parent, dict):
            raise ValueError('expected JSON object')
        value = (field[-1] in parent, encode(parent.pop(field[-1], None)))
        return (call['method'], call['origin'], call['path'], encode(obj)), value
    a, left = normalized(control)
    b, right = normalized(variant)
    if a != b or left == right:
        raise ValueError('expected exactly one changed field on the same endpoint')
    return True
