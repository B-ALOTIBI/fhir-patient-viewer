"""Test doubles: a scripted fake HTTP session and small FHIR builders."""
from __future__ import annotations


import json


class FakeResponse:
    """Behaves like a streamed `requests.Response`: the client reads it with iter_content."""

    def __init__(self, payload=None, status: int = 200, bad_json: bool = False,
                 raw: bytes | None = None, headers: dict | None = None,
                 fail_midstream: BaseException | None = None):
        self.payload, self.status_code, self.bad_json = payload, status, bad_json
        self.raw, self.headers, self.fail_midstream = raw, headers or {}, fail_midstream
        self.closed = False

    def _body(self) -> bytes:
        if self.raw is not None:
            return self.raw
        if self.bad_json:
            return b"not json {"
        return json.dumps(self.payload).encode()

    def iter_content(self, chunk_size: int = 1):
        body = self._body()
        for start in range(0, len(body), chunk_size):
            if self.fail_midstream is not None and start > 0:
                raise self.fail_midstream
            yield body[start:start + chunk_size]
        if self.fail_midstream is not None and not body:
            raise self.fail_midstream

    def json(self):
        return json.loads(self._body())

    def close(self):
        self.closed = True


class FakeSession:
    """`handler(url, params)` returns a FakeResponse, or an exception to raise."""

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, dict]] = []
        self.streams: list[bool] = []
        self.responses: list = []

    def get(self, url, params=None, headers=None, timeout=None, stream=False):
        self.calls.append((url, dict(params or {})))
        self.streams.append(stream)
        result = self.handler(url, dict(params or {}))
        if isinstance(result, BaseException):
            raise result
        self.responses.append(result)
        return result


def bundle(matches=(), included=(), next_url=None):
    entries = ([{"resource": r, "search": {"mode": "match"}} for r in matches]
               + [{"resource": r, "search": {"mode": "include"}} for r in included])
    result = {"resourceType": "Bundle", "type": "searchset", "entry": entries}
    if next_url:
        result["link"] = [{"relation": "next", "url": next_url}]
    return result


def patient(pid, given="Test", family="Person", **fields):
    resource = {"resourceType": "Patient", "id": str(pid),
                "name": [{"given": [given], "family": family}]}
    resource.update(fields)
    return resource
