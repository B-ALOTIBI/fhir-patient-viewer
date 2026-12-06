"""Command line access to the same services and reports as the window.

    python -m fhir_viewer.cli search smith
    python -m fhir_viewer.cli record 18759
    python -m fhir_viewer.cli find vitals      (condition, vitals, medication-request,
                                                 medication-statement, allergy)
    python -m fhir_viewer.cli quality --name david --size 300
    python -m fhir_viewer.cli --server https://example.org/fhir search smith

Importing this module needs no third-party packages, so `--help` works and a missing
dependency produces a clear message instead of a traceback.
"""
from __future__ import annotations

import argparse
import sys

from .config import DEFAULT_BASE_URL, FIND_MAX_RECORDS, SEARCH_LIMIT
from .deps import MissingDependencyError, require
from .errors import FhirError, friendly_message
from .record_kinds import RECORD_KINDS


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _print_hits(result) -> None:
    if not result.hits:
        print("No patients found.")
    else:
        print(f"{'ID':<18}Patient")
        print("-" * 70)
        for hit in result.hits:
            detail = f"  [{hit.detail}]" if hit.detail else ""
            flag = f"  <{hit.flag}>" if hit.flag else ""
            print(f"{hit.id[:16]:<18}{hit.label}{detail}{flag}")
    if result.scanned:
        print(f"\nScanned {result.scanned} records.")
    if result.skipped_in_error:
        print(f"{result.skipped_in_error} record(s) marked entered-in-error were ignored.")
    if result.missing_patients:
        print(f"{result.missing_patients} patient reference(s) point to patients that don't "
              "exist on the server and were skipped.")
    if result.unverified:
        print(f"{result.unverified} patient(s) could not be looked up, so they were left out.")
    if result.stopped_by == "pages":
        print(f"Stopped after {result.pages} requests because the server sends small pages; "
              "raise --max-records to look further.")
    elif result.stopped_by == "records":
        print("Stopped at the --max-records limit; raise it to look further.")
    if not result.complete:
        print("More results exist; narrow your search.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fhir_viewer.cli", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default=DEFAULT_BASE_URL, help="FHIR R4 base URL")
    sub = parser.add_subparsers(dest="command", required=True)

    search = sub.add_parser("search", help="find patients by name")
    search.add_argument("name")
    search.add_argument("--limit", type=_positive_int, default=SEARCH_LIMIT)

    record = sub.add_parser("record", help="show one patient's record")
    record.add_argument("patient_id")

    find = sub.add_parser("find", help="list patients that have a type of record")
    find.add_argument("record_type", nargs="?", default="condition",
                      choices=[kind.slug for kind in RECORD_KINDS])
    find.add_argument("--max-records", type=_positive_int, default=FIND_MAX_RECORDS)

    check = sub.add_parser("quality", help="run the data quality report")
    check.add_argument("--name", help="only patients whose name matches")
    check.add_argument("--size", type=_positive_int, default=300, help="how many patients to analyze")
    return parser


def run(args: argparse.Namespace, client) -> None:
    from . import quality, reports, services

    if args.command == "search":
        _print_hits(services.search_patients(client, args.name, args.limit))
    elif args.command == "record":
        record = services.load_patient_record(client, args.patient_id)
        print(reports.pieces_to_text(reports.build_patient_report(record)))
    elif args.command == "find":
        _print_hits(services.find_patients_with_data(client, args.record_type,
                                                     max_records=args.max_records))
    elif args.command == "quality":
        sample = services.sample_patients(client, args.size, args.name)
        stats = quality.analyze_patients(sample.patients, scope_name=args.name,
                                         requested=args.size, complete_set=sample.complete,
                                         sorted_by_recent=sample.sorted_by_recent)
        print(reports.pieces_to_text(reports.build_quality_report(stats)))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        require("requests")
        from .client import FhirClient   # imported late: it needs `requests`
        run(args, FhirClient(args.server))
    except MissingDependencyError as error:
        print(error, file=sys.stderr)
        return 1
    except FhirError as error:
        print(friendly_message(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
