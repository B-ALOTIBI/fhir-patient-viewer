"""Data quality analysis over a list of Patient resources.

Pure functions only: no network, no GUI. Every rule is deliberately simple and
explainable, and every flag carries a reason so a human can judge it.
"""
from __future__ import annotations

import difflib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations

from . import parsing as P

# ---------- birth dates ----------
BIRTH_PROBLEMS = ("invalid", "future", "over_120")  # real errors; 'partial' is informational


def assess_birth_date(value, today: date | None = None) -> str:
    """One of: missing, invalid, future, over_120, partial, ok.

    'partial' (year or year-month only) is legal in FHIR, so it is reported
    separately and never counted as an error.
    """
    today = today or date.today()
    if value is None or (isinstance(value, str) and not value.strip()):
        return "missing"
    parsed = P.parse_fhir_date(value)
    if parsed is None:
        return "invalid"           # malformed, or an impossible date like 1990-02-31
    if parsed.earliest() > today:
        return "future"
    age = P.age_range(value, today)
    if age is not None and age.low > 120:   # even the youngest possible age is over 120
        return "over_120"
    return "ok" if parsed.precision == "day" else "partial"


# ---------- identifiers ----------
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def id_style(resource_id) -> str:
    """numeric, UUID, other text, 'missing' (no id at all) or 'invalid' (not a string)."""
    if resource_id is None or (isinstance(resource_id, str) and not resource_id.strip()):
        return "missing"
    if isinstance(resource_id, bool) or not isinstance(resource_id, (str, int)):
        return "invalid"
    text = str(resource_id)
    if text.isdigit():
        return "numeric"
    return "UUID" if _UUID.fullmatch(text) else "other text"


# ---------- placeholder / test names ----------
# Deliberately conservative: whole-word matches only, so real surnames such as
# "Testa" or "Demott" are not flagged. We accept missing some junk to avoid
# calling real people placeholders.
PLACEHOLDER_WORDS = frozenset({
    "test", "testing", "tester", "demo", "dummy", "sample", "example", "fake", "unknown",
    "anonymous", "anon", "patient", "noname", "xxx", "zzz", "asdf", "qwerty", "foo", "bar",
    "baz", "lorem", "ipsum"})
PLACEHOLDER_FULL_NAMES = frozenset({"john doe", "jane doe"})


def placeholder_reason(normalized_name: str) -> str | None:
    """Why a (normalized) name looks like test data, or None. Digits in a name are
    almost always a typo or generated data, so they are flagged too."""
    if not normalized_name:
        return None
    if normalized_name in PLACEHOLDER_FULL_NAMES:
        return "generic placeholder name"
    for token in normalized_name.split():
        if token in PLACEHOLDER_WORDS:
            return f"contains the word '{token}'"
        if any(ch.isdigit() for ch in token):
            return "contains digits"
    return None


# ---------- duplicate candidates ----------
REASONS_BY_STRENGTH = ("shared identifier", "same name and birth date",
                       "similar name, same birth date", "same name, day and month swapped")
CONFIDENCE = {"shared identifier": "high", "same name and birth date": "high",
              "similar name, same birth date": "medium",
              "same name, day and month swapped": "medium"}


@dataclass(frozen=True)
class PossibleMember:
    """A record linked to a group by weaker evidence only. Never counted as a member."""
    patient_id: str
    name: str
    reason: str


@dataclass(frozen=True)
class DuplicateGroup:
    patient_ids: tuple[str, ...]      # members: every one is linked by evidence of THIS tier
    names: tuple[str, ...]            # distinct display names of the members
    birth_dates: tuple[str, ...]      # distinct birth dates of the members
    reasons: tuple[str, ...]          # the evidence linking the members, strongest first
    confidence: str                   # 'high' or 'medium'; exact for every member
    possible_members: tuple[PossibleMember, ...] = ()

    @property
    def reason(self) -> str:
        return self.reasons[0]


@dataclass
class DuplicateResult:
    groups: list[DuplicateGroup] = field(default_factory=list)
    gender_conflicts_skipped: int = 0     # would-be matches rejected because genders differ
    cross_group_links: int = 0            # weaker links between two separate high groups: not merged

    @property
    def patients_involved(self) -> int:
        return len({pid for group in self.groups for pid in group.patient_ids})


@dataclass(frozen=True)
class _Record:
    pid: str
    display: str
    name: str                           # normalized
    tokens: frozenset
    birth: P.PartialDate | None         # only full, valid dates are used for matching
    gender: str | None                  # None unless it is a string
    identifiers: frozenset


class _UnionFind:
    def __init__(self, size: int):
        self.parent = list(range(size))

    def find(self, item: int) -> int:
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, a: int, b: int) -> None:
        self.parent[self.find(a)] = self.find(b)


def _records(patients: list[dict], today: date) -> list[_Record]:
    records = []
    for index, patient in enumerate(patients):
        birth_value = patient.get("birthDate")
        birth = (P.parse_fhir_date(birth_value)
                 if assess_birth_date(birth_value, today) == "ok" else None)
        name = P.match_name(patient)
        gender = patient.get("gender")
        records.append(_Record(
            pid=str(patient.get("id") or f"#{index}"),
            display=P.display_name(patient),
            name=name,
            tokens=frozenset(name.split()),
            birth=birth,
            gender=gender if isinstance(gender, str) else None,
            identifiers=frozenset((s, v.lower()) for s, v in P.business_identifiers(patient) if s),
        ))
    return records


def _genders_conflict(a: _Record, b: _Record) -> bool:
    """Two different, definite genders make a name+birthday coincidence much more
    likely to be two people than one record entered twice."""
    definite = {"male", "female", "other"}
    return a.gender in definite and b.gender in definite and a.gender != b.gender


def _similar_names(a: _Record, b: _Record, threshold: float) -> bool:
    if a.tokens == b.tokens:                       # same words, different order
        return True
    small, large = sorted((a.tokens, b.tokens), key=len)
    if len(small) >= 2 and small < large:          # 'david rahman' vs 'david james rahman'
        return True
    for left, right in ((a.name, b.name),
                        (" ".join(sorted(a.tokens)), " ".join(sorted(b.tokens)))):
        matcher = difflib.SequenceMatcher(None, left, right)
        if (matcher.real_quick_ratio() >= threshold and matcher.quick_ratio() >= threshold
                and matcher.ratio() >= threshold):
            return True
    return False


def _strongest_first(reasons) -> tuple[str, ...]:
    return tuple(r for r in REASONS_BY_STRENGTH if r in reasons)


def find_duplicate_groups(patients: list[dict], *, today: date | None = None,
                          similarity: float = 0.88) -> DuplicateResult:
    """Group patient records that may be the same person.

    Evidence is graded. HIGH: a shared business identifier, or the same normalized name and
    birth date. MEDIUM: a similar name with the same birth date, or the same name with day and
    month swapped. Records are only compared inside blocks (same identifier / birth date /
    name+year), so this stays fast.

    How groups are built, so that confidence is never inherited from a different pair:
      * High groups come from high evidence only. Transitivity is fine there: it is the same
        key (or the same identifier), so linked records really are the same claim.
      * Medium evidence never merges two high groups (those links are only counted). A record
        linked to a high group by medium evidence only is listed as a *possible member*, outside
        the member count.
      * Medium groups are made only from records that are in no high group, and only as cliques
        (every pair directly linked). If A~B and B~C but A is not like C, you get two pairs, not
        a chain that pulls A and C together.
    Pairs with two different definite genders are rejected, and counted once, in every check.
    Groups are candidates for review, never proof.
    """
    today = today or date.today()
    records = _records(patients, today)
    pair_reasons: dict[tuple[int, int], set[str]] = defaultdict(set)
    rejected: set[tuple[int, int]] = set()

    def link(a: int, b: int, reason: str) -> None:
        pair_reasons[(min(a, b), max(a, b))].add(reason)

    def link_unless_genders_conflict(a: int, b: int, reason: str) -> None:
        if _genders_conflict(records[a], records[b]):
            rejected.add((min(a, b), max(a, b)))
        else:
            link(a, b, reason)

    by_identifier = defaultdict(list)
    by_name_birth, by_birth, by_name_year = defaultdict(list), defaultdict(list), defaultdict(list)
    for index, record in enumerate(records):
        for identifier in record.identifiers:
            by_identifier[identifier].append(index)
        if record.name and record.birth:
            by_name_birth[(record.name, record.birth)].append(index)
            by_birth[record.birth].append(index)
            by_name_year[(record.name, record.birth.year)].append(index)

    for indexes in by_identifier.values():
        for a, b in combinations(indexes, 2):
            link(a, b, "shared identifier")                 # an identifier outranks gender
    for indexes in by_name_birth.values():
        for a, b in combinations(indexes, 2):
            link_unless_genders_conflict(a, b, "same name and birth date")
    for indexes in by_birth.values():
        for a, b in combinations(indexes, 2):
            if records[a].name != records[b].name and _similar_names(records[a], records[b], similarity):
                link_unless_genders_conflict(a, b, "similar name, same birth date")
    for indexes in by_name_year.values():
        for a, b in combinations(indexes, 2):
            birth_a, birth_b = records[a].birth, records[b].birth
            if birth_a != birth_b and birth_a.month == birth_b.day and birth_a.day == birth_b.month:
                link_unless_genders_conflict(a, b, "same name, day and month swapped")

    # a rejected pair that is nevertheless linked by a shared identifier is not "ignored"
    identifier_pairs = {pair for pair, why in pair_reasons.items() if "shared identifier" in why}
    skipped = len(rejected - identifier_pairs)

    high = {pair: {r for r in why if CONFIDENCE[r] == "high"}
            for pair, why in pair_reasons.items() if any(CONFIDENCE[r] == "high" for r in why)}
    medium = {pair: why for pair, why in pair_reasons.items() if pair not in high}

    def make_group(members: list[int], reasons, confidence: str, possible=()) -> DuplicateGroup:
        ordered = sorted(members)
        return DuplicateGroup(
            patient_ids=tuple(records[i].pid for i in ordered),
            names=tuple(dict.fromkeys(records[i].display for i in ordered)),
            birth_dates=tuple(dict.fromkeys(records[i].birth.isoformat()
                                            for i in ordered if records[i].birth)),
            reasons=_strongest_first(reasons), confidence=confidence,
            possible_members=tuple(possible))

    # ---- high groups: high evidence only ----
    union = _UnionFind(len(records))
    for a, b in high:
        union.union(a, b)
    root_of = {i: union.find(i) for pair in high for i in pair}
    high_members: dict[int, set[int]] = defaultdict(set)
    high_reasons: dict[int, set[str]] = defaultdict(set)
    for (a, b), why in high.items():
        high_members[root_of[a]].update((a, b))
        high_reasons[root_of[a]] |= why

    # ---- weaker evidence: attach, count, or form medium groups ----
    possible: dict[int, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
    cross_group: set[tuple[int, int]] = set()
    free_pairs: dict[tuple[int, int], set[str]] = {}
    for (a, b), why in medium.items():
        root_a, root_b = root_of.get(a), root_of.get(b)
        if root_a is None and root_b is None:
            free_pairs[(a, b)] = why
        elif root_a is not None and root_b is not None:
            if root_a != root_b:
                cross_group.add((a, b))        # never merge two high groups on weak evidence
        else:
            root, free = (root_a, b) if root_a is not None else (root_b, a)
            possible[root][free] |= why

    groups: list[DuplicateGroup] = []
    for root, members in high_members.items():
        extras = [PossibleMember(records[i].pid, records[i].display, _strongest_first(why)[0])
                  for i, why in sorted(possible[root].items())]
        groups.append(make_group(list(members), high_reasons[root], "high", extras))

    # ---- medium groups: only among records in no high group, and only as cliques ----
    medium_union = _UnionFind(len(records))
    for a, b in free_pairs:
        medium_union.union(a, b)
    components: dict[int, set[int]] = defaultdict(set)
    for a, b in free_pairs:
        components[medium_union.find(a)].update((a, b))
    for members in components.values():
        inside = {pair: why for pair, why in free_pairs.items() if pair[0] in members}
        size = len(members)
        if len(inside) == size * (size - 1) // 2:      # every pair directly linked
            groups.append(make_group(list(members), set().union(*inside.values()), "medium"))
        else:                                          # a chain: report each link as its own pair
            groups += [make_group(list(pair), why, "medium") for pair, why in inside.items()]

    groups.sort(key=lambda g: (g.confidence != "high", -len(g.patient_ids), g.names))
    return DuplicateResult(groups, skipped, len(cross_group))


# ---------- the whole analysis ----------
def gender_status(value) -> str:
    """'missing', 'invalid' or 'valid'. Never raises, whatever junk the server sent."""
    if value is None:
        return "missing"
    if not isinstance(value, str):
        return "invalid"
    if not value.strip():
        return "missing"
    return "valid" if value in P.VALID_GENDERS else "invalid"



@dataclass
class QualityStats:
    total: int
    missing_name: int = 0
    missing_gender: int = 0
    invalid_gender: int = 0
    missing_birth: int = 0
    birth_problems: Counter = field(default_factory=Counter)
    partial_birth: int = 0
    no_identifier: int = 0
    id_styles: Counter = field(default_factory=Counter)
    placeholder_reasons: Counter = field(default_factory=Counter)
    placeholder_examples: list = field(default_factory=list)   # (id, name, reason), up to 5
    structural: Counter = field(default_factory=Counter)
    empty_records: int = 0        # nothing at all: no name, gender, birth date, identifier or other details
    sparse_records: int = 0       # at most one of name, gender, birth date, identifier
    information_examples: list = field(default_factory=list)   # (id, name, flag), up to 5
    core_complete: int = 0
    duplicates: DuplicateResult = field(default_factory=DuplicateResult)
    # what was analyzed, for honest reporting
    scope_name: str | None = None
    requested: int | None = None
    complete_set: bool = False
    sorted_by_recent: bool = True

    @property
    def placeholder_count(self) -> int:
        return sum(self.placeholder_reasons.values())


def analyze_patients(patients: list[dict], *, today: date | None = None,
                     scope_name: str | None = None, requested: int | None = None,
                     complete_set: bool = False, sorted_by_recent: bool = True) -> QualityStats:
    today = today or date.today()
    stats = QualityStats(total=len(patients), scope_name=scope_name, requested=requested,
                         complete_set=complete_set, sorted_by_recent=sorted_by_recent)
    for patient in patients:
        raw_id = patient.get("id")
        pid = str(raw_id) if id_style(raw_id) not in ("missing", "invalid") else "?"
        name = P.match_name(patient)
        gender = patient.get("gender")
        birth_status = assess_birth_date(patient.get("birthDate"), today)

        if not name:
            stats.missing_name += 1
        else:
            reason = placeholder_reason(name)
            if reason:
                stats.placeholder_reasons[reason] += 1
                if len(stats.placeholder_examples) < 5:
                    stats.placeholder_examples.append((pid, P.display_name(patient), reason))

        if gender_status(gender) == "missing":
            stats.missing_gender += 1
        elif gender_status(gender) == "invalid":
            stats.invalid_gender += 1

        if birth_status == "missing":
            stats.missing_birth += 1
        elif birth_status in BIRTH_PROBLEMS:
            stats.birth_problems[birth_status] += 1
        elif birth_status == "partial":
            stats.partial_birth += 1

        information = P.information_level(patient)
        if information.level != "ok":
            if information.level == "empty":
                stats.empty_records += 1
            else:
                stats.sparse_records += 1
            if len(stats.information_examples) < 5:
                stats.information_examples.append((pid, P.display_name(patient), information.flag))

        if not P.business_identifiers(patient):
            stats.no_identifier += 1
        stats.id_styles[id_style(raw_id)] += 1

        # resource-level sanity (this is not full FHIR profile validation)
        if patient.get("resourceType") not in (None, "Patient"):
            stats.structural["not a Patient resource"] += 1
        if not patient.get("id"):
            stats.structural["no resource id"] += 1
        if any(isinstance(i, dict) and not str(i.get("value") or "").strip()
               for i in patient.get("identifier") or []):
            stats.structural["identifier entry with no value"] += 1

        if name and gender_status(gender) == "valid" and birth_status in ("ok", "partial"):
            stats.core_complete += 1

    stats.duplicates = find_duplicate_groups(patients, today=today)
    return stats
