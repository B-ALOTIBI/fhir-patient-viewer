"""HTTP transport for FHIR searches: requests, paging and safety checks.

This module knows how to fetch JSON and follow a Bundle's `next` links. It
knows nothing about patients or conditions: that lives in `services`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse, urlunparse

from .config import DEFAULT_BASE_URL, MAX_PAGE_SIZE, MAX_RESPONSE_BYTES
from .deps import require
from .errors import (FhirFormatError, FhirHttpError, FhirInputError, FhirNetworkError)

require("requests")
import requests  # noqa: E402  (checked just above, so a missing package gives a clear message)

__all__ = ["FhirClient", "Page", "Collection", "DEFAULT_BASE_URL", "resource_identity"]

HEADERS = {"Accept": "application/fhir+json"}
_FHIR_ID = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")
_ERROR_BODY_BYTES = 64 * 1024


@dataclass
class Page:
    """One page of a search Bundle."""
    matches: list[dict]        # resources that matched the search
    included: list[dict]       # resources pulled in by _include / _revinclude
    next_url: str | None       # None when this is the last page


@dataclass
class Collection:
    """Resources gathered across pages, up to a limit."""
    matches: list[dict] = field(default_factory=list)
    included: list[dict] = field(default_factory=list)
    complete: bool = True      # True only if the server had nothing more to give
    pages: int = 0


def _read_limited(response, limit: int) -> bytes:
    """Read a response body, refusing anything larger than `limit` bytes."""
    declared = (getattr(response, "headers", None) or {}).get("Content-Length")
    try:
        if declared is not None and int(declared) > limit:
            raise FhirFormatError(f"The response is larger than {limit // (1024 * 1024) or 1} MB, "
                                  "so it was not read")
    except ValueError:
        pass                                   # a garbage Content-Length: fall through to counting
    chunks, size = [], 0
    for chunk in response.iter_content(chunk_size=64 * 1024):
        size += len(chunk)
        if size > limit:
            raise FhirFormatError(f"The response is larger than {limit // (1024 * 1024) or 1} MB, "
                                  "so it was not read")
        chunks.append(chunk)
    return b"".join(chunks)


def _outcome_detail(response) -> str:
    """Pull a readable message out of a FHIR OperationOutcome error body."""
    try:
        body = json.loads(_read_limited(response, _ERROR_BODY_BYTES))
    except (ValueError, FhirFormatError, requests.RequestException):
        return ""
    if not isinstance(body, dict) or body.get("resourceType") != "OperationOutcome":
        return ""
    for issue in body.get("issue") or []:
        if not isinstance(issue, dict):
            continue
        text = issue.get("diagnostics") or (issue.get("details") or {}).get("text")
        if text:
            return str(text)[:200]
    return ""


def resource_identity(resource: dict):
    """A hashable key for deduplicating resources, used by EVERY deduplication in the project.

    Normally (resourceType, id). A resource with no usable id (missing, or a list/dict/bool)
    is identified by its content instead, so a server that repeats a whole page of id-less
    records is still caught. Two id-less resources with identical content are
    indistinguishable, so they count as one. None only if the content cannot be serialised.
    """
    rid = resource.get("id")
    if isinstance(rid, (str, int)) and not isinstance(rid, bool):
        return (resource.get("resourceType"), rid)
    try:
        return ("content", json.dumps(resource, sort_keys=True, default=str))
    except (TypeError, ValueError):
        return None


class FhirClient:
    def __init__(self, base_url: str = DEFAULT_BASE_URL, *, session=None, timeout: float = 20,
                 max_response_bytes: int = MAX_RESPONSE_BYTES):
        self.base_url = base_url.rstrip("/")
        self.session = session if session is not None else requests.Session()
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes

    # ---------- one request ----------
    def get_json(self, url: str, params: dict | None = None) -> dict:
        response = None
        try:
            try:
                response = self.session.get(url, params=params, headers=HEADERS,
                                            timeout=self.timeout, stream=True)
                if response.status_code >= 400:
                    raise FhirHttpError(response.status_code,
                                        f"The server returned HTTP {response.status_code}",
                                        detail=_outcome_detail(response))
                body = _read_limited(response, self.max_response_bytes)
            except requests.Timeout as e:
                raise FhirNetworkError("The request timed out") from e
            except requests.ConnectionError as e:
                raise FhirNetworkError("Could not connect to the server") from e
            except requests.RequestException as e:
                raise FhirNetworkError(f"Network problem ({type(e).__name__})") from e
        finally:
            close = getattr(response, "close", None)
            if close:
                close()
        try:
            data = json.loads(body)
        except ValueError as e:
            raise FhirFormatError("The response was not valid JSON") from e
        if not isinstance(data, dict):
            raise FhirFormatError("The response was not a FHIR resource")
        return data

    def read(self, resource_type: str, resource_id: str) -> dict | None:
        """Read one resource by ID. Returns None if it doesn't exist."""
        if not _FHIR_ID.match(str(resource_id)):
            raise FhirInputError(f"'{resource_id}' is not a valid FHIR ID: use only letters, "
                                 "digits, '-' and '.'")
        try:
            data = self.get_json(f"{self.base_url}/{resource_type}/{resource_id}")
        except FhirHttpError as e:
            if e.status in (404, 410):
                return None
            raise
        if data.get("resourceType") != resource_type:
            raise FhirFormatError(f"Expected a {resource_type} but the server sent "
                                  f"{data.get('resourceType')!r}")
        return data

    # ---------- paging ----------
    @staticmethod
    def _parse_page(bundle: dict, resource_type: str) -> Page:
        if bundle.get("resourceType") != "Bundle":
            raise FhirFormatError(f"Expected a search Bundle but got {bundle.get('resourceType')!r}")
        matches, included = [], []
        for entry in bundle.get("entry") or []:
            resource = entry.get("resource") if isinstance(entry, dict) else None
            if not isinstance(resource, dict):
                continue
            mode = (entry.get("search") or {}).get("mode")
            if mode == "outcome":
                continue
            if mode == "include":
                included.append(resource)
            elif mode == "match" or resource.get("resourceType") == resource_type:
                matches.append(resource)
            else:
                included.append(resource)
        next_url = next((link.get("url") for link in bundle.get("link") or []
                         if isinstance(link, dict) and link.get("relation") == "next"
                         and link.get("url")), None)
        return Page(matches, included, next_url)

    def _safe_next_url(self, url: str) -> str:
        """Only follow `next` links that stay on the server we started with."""
        base, target = urlparse(self.base_url), urlparse(url)
        if (target.hostname or "").lower() != (base.hostname or "").lower():
            raise FhirFormatError("A paging link pointed at a different server, so it was ignored")
        if base.scheme == "https" and target.scheme == "http":
            target = target._replace(scheme="https")  # some servers emit http links
        return urlunparse(target)

    def iter_pages(self, resource_type: str, params: dict | None = None, *, max_pages: int = 50):
        bundle = self.get_json(f"{self.base_url}/{resource_type}", params=params)
        visited: set[str] = set()
        for page_number in range(1, max_pages + 1):
            page = self._parse_page(bundle, resource_type)
            yield page
            if not page.next_url or page_number == max_pages:
                return
            next_url = self._safe_next_url(page.next_url)
            if next_url in visited:   # a server whose 'next' links go round in circles
                raise FhirFormatError("The server's paging links loop back on themselves")
            visited.add(next_url)
            bundle = self.get_json(next_url)

    def collect(self, resource_type: str, params: dict | None = None, *,
                limit: int, max_pages: int = 50) -> Collection:
        """Gather up to `limit` matches, following `next` links.

        `complete` is True only when the server had nothing more to give, so callers can
        tell "these are all of them" from "there are more". That holds even if a server
        ignores `_count` and sends everything in one oversized page: we keep `limit`
        matches and report the result as incomplete, because we know more exist.
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        params = dict(params or {})
        params.setdefault("_count", min(limit, MAX_PAGE_SIZE))
        result = Collection()
        seen_matches: set = set()
        seen_included: set = set()

        for page in self.iter_pages(resource_type, params, max_pages=max_pages):
            result.pages += 1
            for resource in page.matches:
                key = resource_identity(resource)
                if key is not None:
                    if key in seen_matches:
                        continue
                    seen_matches.add(key)
                result.matches.append(resource)
            for resource in page.included:
                key = resource_identity(resource)
                if key is not None:
                    if key in seen_included:
                        continue
                    seen_included.add(key)
                result.included.append(resource)
            result.complete = page.next_url is None
            if len(result.matches) >= limit:
                break
        if len(result.matches) > limit:
            result.matches = result.matches[:limit]
            result.complete = False
        return result
