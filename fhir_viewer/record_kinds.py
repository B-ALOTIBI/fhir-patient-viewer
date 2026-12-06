"""One definition of each record type, used by BOTH "find patients with..." and the patient
record view, so the two can never disagree. Pure data: no third-party imports."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RecordKind:
    slug: str                 # command-line name
    label: str                # window name
    resource_type: str
    params: tuple = ()        # extra search parameters, as (name, value) pairs

    def search_params(self) -> dict:
        return dict(self.params)


RECORD_KINDS = (
    RecordKind("condition", "Condition", "Condition"),
    RecordKind("vitals", "Vital signs", "Observation", (("category", "vital-signs"),)),
    RecordKind("medication-request", "Medication request", "MedicationRequest"),
    RecordKind("medication-statement", "Medication statement", "MedicationStatement"),
    RecordKind("allergy", "Allergy", "AllergyIntolerance"),
)


def record_kind(name: "str | RecordKind") -> RecordKind:
    """Look a kind up by slug or label (case-insensitive)."""
    if isinstance(name, RecordKind):
        return name
    wanted = name.strip().lower()
    for kind in RECORD_KINDS:
        if wanted in (kind.slug, kind.label.lower()):
            return kind
    raise ValueError(f"Unknown record type {name!r}")
