"""A small in-memory FHIR R4 server: just enough search behaviour to run the whole stack
(client, services, quality, reports) end to end without a network.

It deliberately behaves like a real server in the ways that matter here: it caps page size
below what the client asks for, pages with `next` links, supports `_include`, `_id`, `name`,
`patient` and `category`, 404s on unknown ids, and lets references dangle.
"""
from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import parse_qs, urlparse

from .fakes import FakeResponse, FakeSession

_PATIENT_REF = re.compile(r"(?:^|/)Patient/([A-Za-z0-9\-.]+)")


def patient_ref(resource: dict) -> str | None:
    for key in ("subject", "patient"):          # AllergyIntolerance uses `patient`
        target = resource.get(key)
        reference = target.get("reference") if isinstance(target, dict) else None
        match = _PATIENT_REF.search(reference) if isinstance(reference, str) else None
        if match:
            return match.group(1)
    return None


class FakeFhirServer:
    def __init__(self, base: str = "https://fake.example/fhir", *, max_count: int = 50):
        self.base = base
        self.max_count = max_count            # real servers cap _count; the client asks for 100
        self.resources: dict[str, dict[str, dict]] = defaultdict(dict)
        self.requests: list[tuple[str, dict]] = []
        self._searches: dict[str, tuple] = {}

    def add(self, *resources: dict) -> "FakeFhirServer":
        for resource in resources:
            self.resources[resource["resourceType"]][str(resource["id"])] = resource
        return self

    def session(self) -> FakeSession:
        return FakeSession(self.handle)

    # ---------- routing ----------
    def handle(self, url: str, params: dict):
        self.requests.append((url, dict(params)))
        parsed = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if "_getpages" in query:
            return self._page(query["_getpages"], int(query["_offset"]))
        path = parsed.path[len(urlparse(self.base).path):].strip("/")
        parts = path.split("/")
        if len(parts) == 2:
            found = self.resources[parts[0]].get(parts[1])
            return FakeResponse(found) if found else FakeResponse({}, status=404)
        return self._search(parts[0], params)

    # ---------- searching ----------
    @staticmethod
    def _name_matches(patient: dict, needle: str) -> bool:
        needle = needle.lower()
        for name in patient.get("name") or []:
            parts = list(name.get("given") or []) + [name.get("family") or "", name.get("text") or ""]
            if any(str(p).lower().startswith(needle) for p in parts if p):
                return True
        return False

    def _search(self, rtype: str, params: dict):
        items = list(self.resources[rtype].values())
        if rtype == "Patient":
            if "name" in params:
                items = [p for p in items if self._name_matches(p, params["name"])]
            if "_id" in params:
                wanted = set(params["_id"].split(","))
                items = [p for p in items if p["id"] in wanted]
        elif "patient" in params:
            items = [r for r in items if patient_ref(r) == params["patient"]]
        if "category" in params:
            items = [r for r in items if any(
                coding.get("code") == params["category"]
                for category in r.get("category") or [] for coding in category.get("coding") or [])]
        count = min(int(params.get("_count", 20)), self.max_count)
        token = f"s{len(self._searches)}"
        self._searches[token] = (items, count, params.get("_include"))
        return self._page(token, 0)

    def _page(self, token: str, offset: int):
        items, count, include = self._searches[token]
        chunk = items[offset:offset + count]
        entries = [{"resource": r, "search": {"mode": "match"}} for r in chunk]
        if include:
            sent = set()
            for record in chunk:
                pid = patient_ref(record)
                if pid and pid not in sent and pid in self.resources["Patient"]:   # dangling: no include
                    sent.add(pid)
                    entries.append({"resource": self.resources["Patient"][pid],
                                    "search": {"mode": "include"}})
        bundle = {"resourceType": "Bundle", "type": "searchset", "entry": entries}
        if offset + count < len(items):
            bundle["link"] = [{"relation": "next",
                               "url": f"{self.base}?_getpages={token}&_offset={offset + count}"}]
        return FakeResponse(bundle)
