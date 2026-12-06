"""FHIR use-cases built on the client: search, find, sample, load a record.

These return plain data (dataclasses); they never format text or touch the GUI.
"""
from __future__ import annotations

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import parsing as P
from .client import FhirClient, resource_identity
from .config import (FIND_ABSOLUTE_MAX_PAGES, FIND_EXTRA_PAGES, FIND_MAX_RECORDS, FIND_TOP,
                     MAX_PAGE_SIZE, PATIENT_RECORD_LIMIT, SEARCH_LIMIT)
from .errors import FhirError, FhirHttpError, FhirInputError, friendly_message
from .record_kinds import RECORD_KINDS, RecordKind, record_kind

__all__ = ["RECORD_KINDS", "RecordKind", "record_kind", "PATIENT_RECORD_LIMIT", "SEARCH_LIMIT",
           "FIND_TOP", "FIND_MAX_RECORDS"]


_SECTION_KINDS = {"conditions": "condition", "medications": "medication-request",
                  "medication_statements": "medication-statement",
                  "allergies": "allergy", "vitals": "vitals"}


# ======================================================================
# Result types
# ======================================================================
@dataclass
class PatientHit:
    id: str
    label: str
    detail: str = ""
    level: str = "ok"              # information level: 'empty', 'sparse' or 'ok'
    flag: str | None = None        # e.g. 'empty record' or 'sparse: only name'


@dataclass
class HitList:
    hits: list[PatientHit]
    complete: bool                 # False means the server has more than we looked at
    scanned: int = 0               # records scanned (find only)
    skipped_in_error: int = 0      # records marked entered-in-error, not counted (find only)
    missing_patients: int = 0      # references to patients that do not exist (find only)
    unverified: int = 0            # patients we could not look up, so could not check (find only)
    pages: int = 0                 # requests made while scanning (find only)
    stopped_by: str | None = None  # 'records' or 'pages' if a limit ended the scan (find only)


@dataclass
class Section:
    resources: list[dict] = field(default_factory=list)
    error: str | None = None       # friendly message if this section failed to load
    truncated: bool = False        # True if the server has more than we fetched


@dataclass
class PatientRecord:
    patient: dict
    conditions: Section
    medications: Section
    medication_statements: Section
    allergies: Section
    vitals: Section


@dataclass
class PatientSample:
    patients: list[dict]
    complete: bool
    sorted_by_recent: bool


def patient_label(patient: dict) -> str:
    return (f"{P.display_name(patient)}  "
            f"({patient.get('gender') or '-'}, {P.display_date(patient.get('birthDate'))})")


def patient_hit(patient: dict, detail: str = "") -> PatientHit:
    info = P.information_level(patient)
    return PatientHit(str(patient.get("id", "?")), patient_label(patient), detail,
                      info.level, info.flag)


# ======================================================================
# Search by name
# ======================================================================
def search_patients(client: FhirClient, name: str, limit: int = SEARCH_LIMIT) -> HitList:
    name = (name or "").strip()
    if not name:
        raise FhirInputError("Type a name to search for")
    found = client.collect("Patient", {"name": name}, limit=limit)
    return HitList([patient_hit(p) for p in found.matches], complete=found.complete)


# ======================================================================
# Find patients that have a type of record
# ======================================================================
_PATIENT_REF = re.compile(r"(?:^|/)Patient/([A-Za-z0-9\-.]{1,64})")


def referenced_patient_id(resource: dict) -> str | None:
    """Which patient a clinical record belongs to.

    Most resources use `subject`, but AllergyIntolerance uses `patient`.
    """
    for key in ("subject", "patient"):
        target = resource.get(key)
        reference = target.get("reference") if isinstance(target, dict) else None
        if isinstance(reference, str):
            match = _PATIENT_REF.search(reference)
            if match:
                return match.group(1)
    return None


_LOOKUP_CHUNK = 50


def _page_budget(max_records: int) -> int:
    """Enough pages to reach `max_records` at full page size, plus slack for short pages,
    capped so a huge request cannot hammer a shared server."""
    needed = -(-max_records // MAX_PAGE_SIZE)   # ceiling division
    return min(needed + FIND_EXTRA_PAGES, FIND_ABSOLUTE_MAX_PAGES)


def _resolve_patients(client: FhirClient, ids: list[str]) -> tuple[dict[str, dict], set[str]]:
    """Look up patients that `_include` did not return, a chunk of IDs per request.

    Returns (patients found, ids whose lookup FAILED). An id that is in neither was looked up
    successfully and does not exist, which is different from "we could not check".
    """
    found: dict[str, dict] = {}
    failed: set[str] = set()
    for start in range(0, len(ids), _LOOKUP_CHUNK):
        chunk = ids[start:start + _LOOKUP_CHUNK]
        try:
            result = client.collect("Patient", {"_id": ",".join(chunk)}, limit=len(chunk))
        except FhirError:
            failed.update(chunk)
            continue
        found.update({p["id"]: p for p in result.matches
                      if p.get("resourceType") == "Patient" and isinstance(p.get("id"), str)})
    return found, failed


def find_patients_with_data(client: FhirClient, kind: "str | RecordKind", *,
                            top: int = FIND_TOP, max_records: int = FIND_MAX_RECORDS) -> HitList:
    """List patients that have at least one real record of this kind.

    - Uses the same definition as the record view (e.g. vital signs, not every Observation).
    - Ignores records marked entered-in-error.
    - Resolves each page's patients while scanning, so references to patients that do not
      exist cannot use up the quota: scanning continues until `top` patients that DO exist
      are found, `max_records` have been scanned, or the server has nothing more.
    - Reports how many references were dangling, and how many could not be checked at all.
    - Says why it stopped if a limit ended the scan: `stopped_by` is 'records' (reached
      `max_records`) or 'pages' (the request budget ran out, e.g. the server sends short pages).
    """
    kind = record_kind(kind)
    params = {**kind.search_params(), "_include": f"{kind.resource_type}:patient", "_count": 100}
    counts: Counter = Counter()
    patients: dict[str, dict] = {}
    missing: set[str] = set()        # looked up, confirmed not to exist
    unverified: set[str] = set()     # the lookup failed, so we do not know
    seen: set = set()
    scanned = skipped = pages = 0
    complete, broke, stopped_by = True, False, None

    for page in client.iter_pages(kind.resource_type, params, max_pages=_page_budget(max_records)):
        pages += 1
        for resource in page.included:
            if resource.get("resourceType") == "Patient" and isinstance(resource.get("id"), str):
                patients[resource["id"]] = resource
        for record in page.matches:
            key = resource_identity(record)
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            scanned += 1
            if P.is_entered_in_error(record):
                skipped += 1
                continue
            pid = referenced_patient_id(record)
            if pid:
                counts[pid] += 1

        unresolved = [pid for pid in counts
                      if pid not in patients and pid not in missing and pid not in unverified]
        if unresolved:
            found, failed = _resolve_patients(client, unresolved)
            patients.update(found)
            unverified.update(failed)
            missing.update(pid for pid in unresolved if pid not in found and pid not in failed)

        complete = page.next_url is None
        existing = sum(1 for pid in counts if pid in patients)
        if existing >= top:
            broke = True
            break
        if scanned >= max_records:
            broke = True
            if not complete:
                stopped_by = "records"
            break
    if not broke and not complete:
        stopped_by = "pages"          # ran out of requests with the server still having more

    ranked = sorted(((pid, n) for pid, n in counts.items() if pid in patients),
                    key=lambda item: (-item[1], item[0]))[:top]
    hits = [patient_hit(patients[pid], f"{n} {kind.label.lower()} record{'' if n == 1 else 's'}")
            for pid, n in ranked]
    return HitList(hits, complete=complete, scanned=scanned, skipped_in_error=skipped,
                   missing_patients=len(missing & set(counts)),
                   unverified=len(unverified & set(counts)), pages=pages, stopped_by=stopped_by)


# ======================================================================
# Samples for data quality
# ======================================================================
def sample_patients(client: FhirClient, limit: int, name: str | None = None) -> PatientSample:
    """Up to `limit` patients, most recently updated first (when the server allows it)."""
    base = {"name": name} if name else {}
    try:
        found = client.collect("Patient", {**base, "_sort": "-_lastUpdated"}, limit=limit)
        return PatientSample(found.matches, found.complete, True)
    except FhirHttpError as error:
        if error.status != 400:      # 400 = the server rejected _sort: retry without it
            raise
    found = client.collect("Patient", base, limit=limit)
    return PatientSample(found.matches, found.complete, False)


# ======================================================================
# One patient's record
# ======================================================================
def _load_section(client: FhirClient, kind: RecordKind, patient_id: str, limit: int) -> Section:
    """One failing search must not break the others, so errors become part of the Section."""
    try:
        found = client.collect(kind.resource_type,
                               {"patient": patient_id, **kind.search_params()}, limit=limit)
    except FhirError as error:
        return Section(error=friendly_message(error))
    return Section(found.matches, truncated=not found.complete)


def load_patient_record(client: FhirClient, patient_id: str, *,
                        limit: int = PATIENT_RECORD_LIMIT) -> PatientRecord:
    patient = client.read("Patient", patient_id)
    if patient is None:
        raise FhirHttpError(404, f"No patient with ID '{patient_id}'")
    # five independent searches run in parallel instead of one after another
    with ThreadPoolExecutor(max_workers=len(_SECTION_KINDS)) as pool:
        futures = {section: pool.submit(_load_section, client, record_kind(slug), patient_id, limit)
                   for section, slug in _SECTION_KINDS.items()}
        sections = {section: future.result() for section, future in futures.items()}
    return PatientRecord(patient=patient, **sections)
