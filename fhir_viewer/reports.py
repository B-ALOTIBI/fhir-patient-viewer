"""Turn results into styled text pieces: [(text, tag), ...].

Pure formatting: the GUI maps tags to fonts and colours, and the command line
just joins the text. Tags: title, h (heading), dim, warn, err, or None.
"""
from __future__ import annotations

from datetime import date

from . import parsing as P
from .quality import QualityStats
from .services import PatientRecord, Section

Pieces = list[tuple[str, "str | None"]]
VITALS_SHOWN = 15
BULLET = "\u2022"


def pieces_to_text(pieces: Pieces) -> str:
    return "".join(text for text, _ in pieces)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


# ======================================================================
# One patient's record
# ======================================================================
def _information_banner(patient: dict, sections: tuple) -> Pieces:
    """Warn when the patient, or their clinical record, says (almost) nothing.

    Never claims 'no clinical records' if any section failed to load or was cut short.
    """
    info = P.information_level(patient)
    failed = any(s.error for s in sections)
    cut_short = any(s.truncated for s in sections)
    total = sum(len(s.resources) for s in sections)
    visible = sum(1 for s in sections for r in s.resources if not P.is_entered_in_error(r))
    no_clinical = not failed and not cut_short and total == 0
    only_errors = not failed and total > 0 and visible == 0

    lines: list[str] = []
    if info.level == "empty" and no_clinical:
        lines.append("Empty record: no demographic details and no clinical records.")
    else:
        if info.level == "empty":
            lines.append("No demographic details: no name, gender, birth date, identifier or "
                         "other information.")
        elif info.level == "sparse":
            lines.append(f"Sparse demographics: {info.flag.removeprefix('sparse: ')}.")
        if no_clinical:
            lines.append("No clinical records on file (conditions, medications, allergies, "
                         "vital signs).")
        elif only_errors:
            lines.append("Every clinical entry is marked entered-in-error, so none are shown.")
    return [(f"{line}\n", "warn") for line in lines]



def build_patient_report(record: PatientRecord, today: date | None = None) -> Pieces:
    out: Pieces = []
    patient = record.patient

    out.append((P.display_name(patient) + "\n", "title"))
    birth = patient.get("birthDate")
    age = P.age_range(birth, today)
    out.append((f"Gender: {patient.get('gender') or '-'}    Born: {P.display_date(birth)}"
                + (f" (age {age})" if age is not None else "")
                + f"    ID: {patient.get('id', '?')}\n", "dim"))

    all_sections = (record.conditions, record.medications, record.medication_statements,
                    record.allergies, record.vitals)
    out.extend(_information_banner(patient, all_sections))

    def section(title: str, data: Section, render, *, limit: int | None = None,
                key=None, reverse=False, gap=None) -> None:
        shown = [r for r in data.resources if not P.is_entered_in_error(r)]
        hidden = len(data.resources) - len(shown)
        if key:
            shown.sort(key=key, reverse=reverse)
        total = len(shown)
        flagged = sum(1 for r in shown if gap and gap(r)) if gap else 0
        if limit is not None:
            shown = shown[:limit]
        suffix = f", {flagged} flagged" if flagged else ""
        out.append((f"\n{title} ({total}{suffix})\n", "h"))
        if data.error:
            out.append((f"  could not load: {data.error}\n", "err"))
            return
        if not shown:
            out.append(("  none on record\n", "dim"))
        for resource in shown:
            problem = gap(resource) if gap else None
            out.append((f"  {BULLET} {render(resource)}", None))
            out.append((f"  [{problem}]" if problem else "", "warn"))
            out.append(("\n", None))
        if limit is not None and total > limit:
            out.append((f"  showing the latest {limit} of {total}\n", "dim"))
        if hidden:
            out.append((f"  {_plural(hidden, 'entry')} marked entered-in-error hidden\n", "dim"))
        if data.truncated:
            out.append(("  the server has more records than were fetched\n", "dim"))

    def condition(resource: dict) -> str:
        line = P.condition_line(resource)
        text = line.name
        if line.clinical_status:
            text += f"  [{line.clinical_status}]"
        if line.verification:
            text += f"  ({line.verification})"
        if line.when:
            text += f"  {line.when_label} {line.when}"
        return text

    def medication(resource: dict) -> str:
        line = P.medication_line(resource)
        text = f"{line.name}  [{line.status or '-'}]"
        if line.dosage:
            text += f"  {line.dosage}"
        return text + f"  ({line.source}" + (f", {line.when})" if line.when else ")")

    def allergy(resource: dict) -> str:
        line = P.allergy_line(resource)
        text = line.name
        if line.criticality:
            text += f"  criticality {line.criticality}"
        if line.status:
            text += f"  [{line.status}]"
        if line.reaction:
            text += f"  reaction: {line.reaction}"
        return text

    def vital(resource: dict) -> str:
        line = P.observation_line(resource)
        text = f"{P.display_date(line.when)}  {line.label}: {line.value}"
        if line.flag:
            text += f"  [{line.flag}]"
        if line.reference:
            text += f"  (ref {line.reference})"
        if line.status:
            text += f"  ({line.status})"
        return text

    section("Conditions", record.conditions, condition, gap=P.condition_gap)
    section("Medications", Section(
        record.medications.resources + record.medication_statements.resources,
        record.medications.error or record.medication_statements.error,
        record.medications.truncated or record.medication_statements.truncated), medication,
        gap=P.medication_gap)
    section("Allergies", record.allergies, allergy, gap=P.allergy_gap)
    # the same timestamp drives both the sort order and the date shown
    section("Recent vitals", record.vitals, vital, limit=VITALS_SHOWN,
            key=P.observation_sort_key, reverse=True, gap=P.observation_gap)
    return out


# ======================================================================
# Data quality
# ======================================================================
_BIRTH_PROBLEM_LABEL = {"invalid": "unreadable or impossible", "future": "in the future",
                        "over_120": "implying an age over 120"}


def build_quality_report(stats: QualityStats) -> Pieces:
    out: Pieces = []
    add = lambda text, tag=None: out.append((text, tag))  # noqa: E731
    total = stats.total

    add("Data quality report\n", "title")
    if not total:
        add("\nNo patients were returned, so there is nothing to analyze.\n", "dim")
        return out

    def pct(count: int) -> str:
        return f"{100 * count / total:.0f}%"

    def line(label: str, count: int, *, bad: bool = True) -> None:
        add(f"  {BULLET} {label}: {count} ({pct(count)})\n", "warn" if bad and count else None)

    # ---- scope, stated honestly ----
    name = stats.scope_name
    order = "most recently updated first" if stats.sorted_by_recent else "in server order"
    if name and stats.complete_set:
        scope = f"all {_plural(total, 'patient')} whose name matches '{name}'"
    elif name:
        scope = f"the first {_plural(total, 'patient')} whose name matches '{name}' ({order}; more exist)"
    elif stats.complete_set:
        scope = f"all {_plural(total, 'patient')} on the server"
    else:
        scope = f"{_plural(total, 'patient')} from the server ({order}; more exist)"
    add(f"Scope: {scope}\n", "dim")

    add("\nCore demographics\n", "h")
    line("Complete (a name, a valid gender, and a usable birth date)", stats.core_complete, bad=False)

    add("\nMissing fields\n", "h")
    line("No name", stats.missing_name)
    line("No gender", stats.missing_gender)
    line("No birth date", stats.missing_birth)

    add("\nRecords with little or no information\n", "h")
    line("Empty (no name, gender, birth date, identifier or other details)", stats.empty_records)
    line("Sparse (at most one of name, gender, birth date, identifier)", stats.sparse_records)
    for pid, shown_name, flag in stats.information_examples:
        add(f"    e.g. {shown_name} (ID {pid[:8]}): {flag}\n", "dim")

    add("\nImplausible values\n", "h")
    line("Gender outside FHIR's allowed values", stats.invalid_gender)
    problems = [(kind, stats.birth_problems[kind]) for kind in ("invalid", "future", "over_120")
                if stats.birth_problems[kind]]
    for kind, count in problems:
        line(f"Birth date {_BIRTH_PROBLEM_LABEL[kind]}", count)
    if not problems:
        add(f"  {BULLET} No birth date problems found\n", "dim")
    if stats.partial_birth:
        line("Birth date has year or month only (legal in FHIR, so not an error)",
             stats.partial_birth, bad=False)

    add("\nIdentifiers\n", "h")
    for style, count in stats.id_styles.most_common():
        line(f"Resource ID is {style}", count, bad=False)
    line("No business identifier with a value (e.g. an MRN)", stats.no_identifier)

    add("\nResource-level checks\n", "h")
    if stats.structural:
        for problem, count in stats.structural.most_common():
            line(problem.capitalize(), count)
    else:
        add(f"  {BULLET} No problems found (basic checks only; this is not full FHIR validation)\n",
            "dim")

    add("\nPossible duplicates (candidates for review, not proof)\n", "h")
    dup = stats.duplicates
    if dup.groups:
        high = sum(1 for g in dup.groups if g.confidence == "high")
        add(f"  {_plural(len(dup.groups), 'group')} covering "
            f"{_plural(dup.patients_involved, 'patient')} ({pct(dup.patients_involved)}); "
            f"{high} high confidence, {len(dup.groups) - high} medium\n", "warn")
        for group in dup.groups[:5]:
            ids = ", ".join(i[:8] for i in group.patient_ids[:4])
            more = ", ..." if len(group.patient_ids) > 4 else ""
            names = " / ".join(group.names[:3])
            born = ", ".join(group.birth_dates[:2])
            add(f"  {BULLET} {names}" + (f", born {born}" if born else "")
                + f": {len(group.patient_ids)} records; evidence: {'; '.join(group.reasons)}; "
                  f"{group.confidence} confidence (IDs {ids}{more})\n")
            for extra in group.possible_members[:3]:
                add(f"      also possibly the same person (weaker evidence, not counted): "
                    f"{extra.name} (ID {extra.patient_id[:8]}), {extra.reason}\n", "dim")
    else:
        add(f"  {BULLET} None found in this sample\n", "dim")
    if dup.cross_group_links:
        add(f"  {_plural(dup.cross_group_links, 'weaker link')} between separate high-confidence "
            "groups were not used to merge them\n", "dim")
    if dup.gender_conflicts_skipped:
        add(f"  {_plural(dup.gender_conflicts_skipped, 'pair')} with the same name and birth date "
            "ignored because their genders differ\n", "dim")

    add("\nNames that look like test data\n", "h")
    if stats.placeholder_reasons:
        for reason, count in stats.placeholder_reasons.most_common():
            line(reason.capitalize(), count)
        for pid, shown_name, reason in stats.placeholder_examples:
            add(f"    e.g. {shown_name} (ID {pid[:8]}): {reason}\n", "dim")
    else:
        add(f"  {BULLET} None found\n", "dim")

    add("\nWhat this does not check\n", "h")
    for item in ("Whether patients have any clinical records (conditions, observations, ...).",
                 "Whether codes in those records are valid.",
                 "Conformance to FHIR profiles (a server's $validate operation does that).",
                 "Addresses, phone numbers and other demographics."):
        add(f"  {BULLET} {item}\n", "dim")

    add("\nRead this with care\n", "h")
    notes = []
    if total < 30:
        notes.append(f"Only {_plural(total, 'patient')} analyzed, so percentages swing a lot.")
    if not stats.complete_set:
        notes.append("This is the first part of the server's results, not a random sample.")
    if name:
        notes.append(f"Name search matches the start of any name part, so '{name}' can also "
                     "find longer names that begin with it.")
    notes += ["Duplicate matching uses names, birth dates and identifiers only. It misses "
              "misspellings beyond simple ones, and common names can match by chance.",
              "Name checks are simple rules and will miss some test data and flag a few real names.",
              "Public test servers are shared sandboxes full of generated and experimental "
              "records, so results describe that server on that day, not real health data."]
    for note in notes:
        add(f"  {BULLET} {note}\n", "dim")
    return out
