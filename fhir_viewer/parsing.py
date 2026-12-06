"""Pure helpers for reading FHIR R4 JSON.

Nothing here touches the network or the UI, and nothing assumes a field
exists: every FHIR element is optional, and public test data is messy.
"""
from __future__ import annotations

import calendar
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

NO_VALUE = "-"
UNKNOWN = "(unknown)"
NO_NAME = "(no name)"
VALID_GENDERS = frozenset({"male", "female", "other", "unknown"})
LOINC = "http://loinc.org"


# ======================================================================
# Dates
# ======================================================================
# FHIR dates may be partial (YYYY, YYYY-MM) and dateTimes may carry a time zone.
_DATE_RE = re.compile(
    r"^(\d{4})(?:-(\d{2})(?:-(\d{2})"
    r"(?:T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?)?)?$"
)


@dataclass(frozen=True)
class PartialDate:
    year: int
    month: int | None = None
    day: int | None = None

    @property
    def precision(self) -> str:
        return "day" if self.day else "month" if self.month else "year"

    def earliest(self) -> date:
        return date(self.year, self.month or 1, self.day or 1)

    def latest(self) -> date:
        month = self.month or 12
        return date(self.year, month, self.day or calendar.monthrange(self.year, month)[1])

    def isoformat(self) -> str:
        if self.day:
            return f"{self.year:04d}-{self.month:02d}-{self.day:02d}"
        if self.month:
            return f"{self.year:04d}-{self.month:02d}"
        return f"{self.year:04d}"


def parse_fhir_date(value) -> PartialDate | None:
    """Parse a FHIR date (or the date part of a dateTime). None if invalid.

    Rejects impossible dates such as 1990-02-31, and accepts partial ones.
    """
    if not isinstance(value, str):
        return None
    match = _DATE_RE.match(value.strip())
    if not match:
        return None
    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else None
    day = int(match.group(3)) if match.group(3) else None
    if year < 1:
        return None
    if month is not None and not 1 <= month <= 12:
        return None
    if day is not None and not 1 <= day <= calendar.monthrange(year, month)[1]:
        return None
    return PartialDate(year, month, day)


def to_datetime(value) -> datetime | None:
    """A timezone-aware (UTC) datetime for sorting; None if unparseable.

    Partial dates map to the start of their period; a missing time zone is
    treated as UTC.
    """
    parsed = parse_fhir_date(value)
    if parsed is None:
        return None
    match = _DATE_RE.match(value.strip())
    hour, minute, second, tz = match.group(4), match.group(5), match.group(6), match.group(7)
    try:
        tzinfo = timezone.utc
        if tz and tz != "Z":
            sign = 1 if tz[0] == "+" else -1
            tzinfo = timezone(sign * timedelta(hours=int(tz[1:3]), minutes=int(tz[4:6])))
        start = parsed.earliest()
        return datetime(start.year, start.month, start.day,
                        int(hour or 0), int(minute or 0), int(second or 0), tzinfo=tzinfo)
    except ValueError:
        return None


def display_date(value) -> str:
    """'-' if missing, 'invalid date' if present but unreadable, else the date as written."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return NO_VALUE
    parsed = parse_fhir_date(value)
    return parsed.isoformat() if parsed else "invalid date"


@dataclass(frozen=True)
class AgeRange:
    """Age in whole years. low != high when the birth date is partial."""
    low: int
    high: int

    def __str__(self) -> str:
        return str(self.low) if self.low == self.high else f"{self.low}-{self.high}"


def _age_on(born: date, today: date) -> int:
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def age_range(birth, today: date | None = None) -> AgeRange | None:
    """Age from a (possibly partial) birth date; None if invalid or in the future."""
    parsed = parse_fhir_date(birth)
    today = today or date.today()
    if parsed is None or parsed.earliest() > today:
        return None
    oldest = _age_on(parsed.earliest(), today)
    youngest = _age_on(min(parsed.latest(), today), today)
    return AgeRange(youngest, oldest)


# ======================================================================
# Names
# ======================================================================
# Prefer the name a person is actually known by; 'old' and 'maiden' come last.
_USE_RANK = {"official": 0, "usual": 1, None: 2, "temp": 3, "nickname": 4,
             "anonymous": 5, "maiden": 6, "old": 7}
_EXPIRED_RANK = 8


def _strings(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def name_text(human_name: dict, *, with_affixes: bool = True) -> str:
    """One HumanName as text: given + family, or the free-text field as a fallback."""
    prefix, suffix = _strings(human_name.get("prefix")), _strings(human_name.get("suffix"))
    family = human_name.get("family")
    family = family.strip() if isinstance(family, str) else ""
    core = " ".join(_strings(human_name.get("given")) + ([family] if family else []))
    if not core:
        text = human_name.get("text")
        return text.strip() if isinstance(text, str) else ""
    if not with_affixes:
        return core
    shown = " ".join(prefix + [core])
    return f"{shown}, {' '.join(suffix)}" if suffix else shown


def _name_rank(human_name: dict, today: date) -> int:
    use = human_name.get("use")
    rank = _USE_RANK.get(use if isinstance(use, str) else None, 2)
    end = parse_fhir_date((human_name.get("period") or {}).get("end"))
    if end is not None and end.latest() < today:
        return _EXPIRED_RANK  # a name whose period has ended is no longer current
    return rank


def best_name(patient: dict, *, with_affixes: bool = True, today: date | None = None) -> str:
    """The most appropriate name, or '' if the patient has none.

    Respects `use` (official > usual > unlabelled > the rest), ignores names
    whose period has ended unless nothing else exists, and falls back to the
    free-text field.
    """
    today = today or date.today()
    candidates = []
    for index, human_name in enumerate(patient.get("name") or []):
        if not isinstance(human_name, dict):
            continue
        text = name_text(human_name, with_affixes=with_affixes)
        if text:
            candidates.append((_name_rank(human_name, today), index, text))
    return min(candidates)[2] if candidates else ""


def display_name(patient: dict) -> str:
    return best_name(patient) or NO_NAME


def normalize_text(value) -> str:
    """Lower-case, accent-free, punctuation-free text for comparing names.

    Unicode-aware, so Arabic, Chinese etc. names survive instead of vanishing.
    """
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[\W_]+", " ", text.lower()).split())


def match_name(patient: dict) -> str:
    """Normalized name without titles or suffixes, used for duplicate matching."""
    return normalize_text(best_name(patient, with_affixes=False))


def business_identifiers(patient: dict) -> list[tuple[str, str]]:
    """(system, value) pairs for identifiers that actually have a value."""
    found = []
    for identifier in patient.get("identifier") or []:
        if not isinstance(identifier, dict):
            continue
        value = str(identifier.get("value") or "").strip()
        if value:
            found.append((str(identifier.get("system") or "").strip(), value))
    return found


# ======================================================================
# Codes and quantities
# ======================================================================
def concept_text(concept) -> str:
    """CodeableConcept -> best human-readable label."""
    if not isinstance(concept, dict):
        return UNKNOWN
    text = concept.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    codings = [c for c in concept.get("coding") or [] if isinstance(c, dict)]
    for coding in codings:
        if coding.get("display"):
            return str(coding["display"])
    return str(codings[0].get("code") or UNKNOWN) if codings else UNKNOWN


def has_code(concept, system: str | None, code: str) -> bool:
    if not isinstance(concept, dict):
        return False
    return any(isinstance(c, dict) and c.get("code") == code
               and (system is None or c.get("system") == system)
               for c in concept.get("coding") or [])


def first_code(concept) -> str | None:
    if not isinstance(concept, dict):
        return None
    for coding in concept.get("coding") or []:
        if isinstance(coding, dict) and coding.get("code"):
            return str(coding["code"])
    return None


def _num(value) -> str:
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


def _unit(quantity: dict) -> str:
    return str(quantity.get("unit") or quantity.get("code") or "")


def format_quantity(quantity) -> str | None:
    if not isinstance(quantity, dict) or quantity.get("value") is None:
        return None
    return f"{quantity.get('comparator') or ''}{_num(quantity['value'])} {_unit(quantity)}".strip()


def _range_text(rng) -> str | None:
    """Range (or referenceRange) with low/high Quantities -> '60-100 bpm'."""
    if not isinstance(rng, dict):
        return None
    low, high = rng.get("low"), rng.get("high")
    lo = _num(low["value"]) if isinstance(low, dict) and low.get("value") is not None else None
    hi = _num(high["value"]) if isinstance(high, dict) and high.get("value") is not None else None
    unit = _unit(high) if hi is not None and isinstance(high, dict) and _unit(high) else (
        _unit(low) if lo is not None and isinstance(low, dict) else "")
    if lo is not None and hi is not None:
        return f"{lo}-{hi} {unit}".strip()
    if lo is not None:
        return f">= {lo} {unit}".strip()
    if hi is not None:
        return f"<= {hi} {unit}".strip()
    return None


def value_text(resource: dict) -> str | None:
    """Render an Observation/Component `value[x]`. None if there is no value."""
    if "valueQuantity" in resource:
        return format_quantity(resource["valueQuantity"])
    if "valueCodeableConcept" in resource:
        return concept_text(resource["valueCodeableConcept"])
    if "valueString" in resource:
        return str(resource["valueString"])
    if "valueBoolean" in resource:
        return "yes" if resource["valueBoolean"] else "no"
    if "valueInteger" in resource:
        return str(resource["valueInteger"])
    if "valueRange" in resource:
        return _range_text(resource["valueRange"])
    if "valueRatio" in resource:
        ratio = resource["valueRatio"] if isinstance(resource["valueRatio"], dict) else {}
        num, den = format_quantity(ratio.get("numerator")), format_quantity(ratio.get("denominator"))
        return f"{num} : {den}" if num and den else None
    if "valueTime" in resource or "valueDateTime" in resource:
        return str(resource.get("valueTime") or resource.get("valueDateTime"))
    if "valuePeriod" in resource:
        period = resource["valuePeriod"] if isinstance(resource["valuePeriod"], dict) else {}
        return f"{display_date(period.get('start'))} to {display_date(period.get('end'))}"
    other = next((k for k in resource if k.startswith("value")), None)
    return f"({other[5:]} not displayed)" if other else None


# ======================================================================
# Record status
# ======================================================================
def is_entered_in_error(resource: dict) -> bool:
    """True for records the source system flagged as mistakes: never show them as real."""
    return (resource.get("status") == "entered-in-error"
            or has_code(resource.get("verificationStatus"), None, "entered-in-error"))


# ======================================================================
# Observations
# ======================================================================
_SYSTOLIC, _DIASTOLIC = "8480-6", "8462-4"  # LOINC codes
_INTERPRETATION = {"H": "high", "HH": "critically high", "L": "low", "LL": "critically low",
                   "N": "normal", "A": "abnormal", "AA": "critically abnormal"}


def _component_value(component: dict) -> str:
    value = value_text(component)
    if value is not None:
        return value
    if component.get("dataAbsentReason"):
        return f"(no value: {concept_text(component['dataAbsentReason'])})"
    return NO_VALUE


def components_text(components: list) -> str:
    """Multi-part observations. Blood pressure becomes '120/80 mmHg' when the
    LOINC systolic/diastolic codes and units line up; otherwise each part is listed."""
    parts = [c for c in components if isinstance(c, dict)]
    systolic = next((c for c in parts if has_code(c.get("code"), LOINC, _SYSTOLIC)), None)
    diastolic = next((c for c in parts if has_code(c.get("code"), LOINC, _DIASTOLIC)), None)
    if systolic and diastolic:
        sq, dq = systolic.get("valueQuantity"), diastolic.get("valueQuantity")
        if (isinstance(sq, dict) and isinstance(dq, dict) and sq.get("value") is not None
                and dq.get("value") is not None and _unit(sq) == _unit(dq)):
            return f"{_num(sq['value'])}/{_num(dq['value'])} {_unit(sq)}".strip()
    return "; ".join(f"{concept_text(c.get('code'))}: {_component_value(c)}" for c in parts)


def observation_value(observation: dict) -> str:
    direct = value_text(observation)
    if direct is not None:
        return direct
    if isinstance(observation.get("component"), list) and observation["component"]:
        return components_text(observation["component"])
    if observation.get("dataAbsentReason"):
        return f"(no value: {concept_text(observation['dataAbsentReason'])})"
    return NO_VALUE


def observation_time(observation: dict) -> str | None:
    """The one timestamp used for BOTH display and sorting."""
    for key in ("effectiveDateTime", "effectiveInstant"):
        if isinstance(observation.get(key), str) and observation[key].strip():
            return observation[key]
    period = observation.get("effectivePeriod")
    if isinstance(period, dict) and isinstance(period.get("start"), str) and period["start"].strip():
        return period["start"]
    if isinstance(observation.get("issued"), str) and observation["issued"].strip():
        return observation["issued"]
    return None


def observation_sort_key(observation: dict) -> datetime:
    """Newest first when reversed; undated observations sort as oldest."""
    return to_datetime(observation_time(observation)) or datetime.min.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class ObservationLine:
    when: str | None
    label: str
    value: str
    flag: str | None
    reference: str | None
    status: str | None


def observation_line(observation: dict) -> ObservationLine:
    interpretation = observation.get("interpretation")
    flag = None
    if isinstance(interpretation, list) and interpretation:
        code = first_code(interpretation[0])
        flag = _INTERPRETATION.get(code, concept_text(interpretation[0]))
    ranges = observation.get("referenceRange")
    reference = None
    if isinstance(ranges, list) and ranges and isinstance(ranges[0], dict):
        reference = ranges[0].get("text") or _range_text(ranges[0])
    status = observation.get("status")
    return ObservationLine(
        when=observation_time(observation),
        label=concept_text(observation.get("code")),
        value=observation_value(observation),
        flag=flag,
        reference=str(reference) if reference else None,
        status=status if status not in (None, "final") else None,  # only mention unusual status
    )


# ======================================================================
# Conditions, medications, allergies
# ======================================================================
@dataclass(frozen=True)
class ConditionLine:
    name: str
    clinical_status: str | None
    verification: str | None
    when_label: str | None   # 'onset' or 'recorded': they are different things
    when: str | None


def condition_line(condition: dict) -> ConditionLine:
    status = first_code(condition.get("clinicalStatus")) or (
        concept_text(condition["clinicalStatus"]) if condition.get("clinicalStatus") else None)
    verification = first_code(condition.get("verificationStatus"))
    verification = None if verification in (None, "confirmed") else verification

    when_label = when = None
    if condition.get("onsetDateTime"):
        when_label, when = "onset", display_date(condition["onsetDateTime"])
    elif isinstance(condition.get("onsetPeriod"), dict) and condition["onsetPeriod"].get("start"):
        when_label, when = "onset", display_date(condition["onsetPeriod"]["start"])
    elif isinstance(condition.get("onsetAge"), dict) and format_quantity(condition["onsetAge"]):
        when_label, when = "onset at age", format_quantity(condition["onsetAge"])
    elif condition.get("onsetString"):
        when_label, when = "onset", str(condition["onsetString"])
    elif condition.get("recordedDate"):
        when_label, when = "recorded", display_date(condition["recordedDate"])
    return ConditionLine(concept_text(condition.get("code")), status, verification, when_label, when)


@dataclass(frozen=True)
class MedicationLine:
    name: str
    status: str | None
    dosage: str | None
    when: str | None
    source: str   # 'prescribed' or 'patient-reported'


def medication_name(resource: dict) -> str:
    """medication[x] can be inline, a contained resource ('#id'), or a reference."""
    concept = resource.get("medicationCodeableConcept")
    if isinstance(concept, dict):
        return concept_text(concept)
    reference = resource.get("medicationReference")
    if isinstance(reference, dict):
        target = str(reference.get("reference") or "")
        if target.startswith("#"):
            for contained in resource.get("contained") or []:
                if (isinstance(contained, dict) and contained.get("id") == target[1:]
                        and contained.get("resourceType") == "Medication"):
                    return concept_text(contained.get("code"))
        if reference.get("display"):
            return str(reference["display"])
        if target:
            return f"{target} (not resolved)"
    return UNKNOWN


def medication_line(resource: dict) -> MedicationLine:
    dosage_list = resource.get("dosageInstruction") or resource.get("dosage") or []
    dosage = None
    if isinstance(dosage_list, list) and dosage_list and isinstance(dosage_list[0], dict):
        dosage = dosage_list[0].get("text") or None
    period = resource.get("effectivePeriod")
    when = (resource.get("authoredOn") or resource.get("effectiveDateTime")
            or (period.get("start") if isinstance(period, dict) else None)
            or resource.get("dateAsserted"))
    source = "patient-reported" if resource.get("resourceType") == "MedicationStatement" else "prescribed"
    return MedicationLine(medication_name(resource), resource.get("status"),
                          str(dosage) if dosage else None,
                          display_date(when) if when else None, source)


@dataclass(frozen=True)
class AllergyLine:
    name: str
    criticality: str | None
    status: str | None
    reaction: str | None


def allergy_line(allergy: dict) -> AllergyLine:
    reaction = None
    reactions = allergy.get("reaction")
    if isinstance(reactions, list) and reactions and isinstance(reactions[0], dict):
        manifestations = reactions[0].get("manifestation") or []
        if manifestations:
            reaction = concept_text(manifestations[0])
    return AllergyLine(concept_text(allergy.get("code")), allergy.get("criticality"),
                       first_code(allergy.get("clinicalStatus")), reaction)


# ======================================================================
# How much information is there?
# ======================================================================
CORE_FIELDS = ("name", "gender", "birth date", "identifier")
_OTHER_FIELDS = ("address", "telecom", "contact", "communication", "maritalStatus",
                 "generalPractitioner", "managingOrganization", "photo", "link",
                 "deceasedBoolean", "deceasedDateTime", "multipleBirthBoolean",
                 "multipleBirthInteger")


def _has_content(value) -> bool:
    """True if a JSON value holds something: [{}] and '  ' do not, False/0 do."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(_has_content(item) for item in value)
    if isinstance(value, dict):
        return any(_has_content(item) for item in value.values())
    return True


@dataclass(frozen=True)
class InformationLevel:
    level: str                 # 'empty' (nothing), 'sparse' (at most one core field) or 'ok'
    core: tuple[str, ...]      # which of CORE_FIELDS are present
    has_other: bool            # address, phone, contacts, etc.

    @property
    def flag(self) -> str | None:
        """Short text for lists and reports; None when the record has enough information."""
        if self.level == "empty":
            return "empty record"
        if self.level == "sparse":
            return f"sparse: only {', '.join(self.core) or 'other details'}"
        return None


def information_level(patient: dict) -> InformationLevel:
    """How much does this Patient record actually say?

    Generated narrative text and bookkeeping (id, meta) do not count as information.
    A birth date counts as present even if it is unreadable: it is checked elsewhere.
    """
    core = []
    if best_name(patient):
        core.append("name")
    for field_name, label in (("gender", "gender"), ("birthDate", "birth date")):
        value = patient.get(field_name)
        if isinstance(value, str) and value.strip():
            core.append(label)
    if business_identifiers(patient):
        core.append("identifier")
    has_other = any(_has_content(patient.get(key)) for key in _OTHER_FIELDS)
    if not core and not has_other:
        level = "empty"
    elif len(core) <= 1:
        level = "sparse"
    else:
        level = "ok"
    return InformationLevel(level, tuple(core), has_other)


# Individual clinical entries that say nothing useful
def condition_gap(condition: dict) -> str | None:
    return "no information" if concept_text(condition.get("code")) == UNKNOWN else None


def medication_gap(resource: dict) -> str | None:
    return "no information" if medication_name(resource) == UNKNOWN else None


def allergy_gap(allergy: dict) -> str | None:
    return "no information" if concept_text(allergy.get("code")) == UNKNOWN else None


def observation_gap(observation: dict) -> str | None:
    """'no information' if there is neither a recognisable name nor a value; 'no value' if
    there is a name but nothing measured and no stated reason (an explained absence is fine)."""
    if observation_value(observation) != NO_VALUE:
        return None
    return "no information" if concept_text(observation.get("code")) == UNKNOWN else "no value"
