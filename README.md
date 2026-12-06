# FHIR Patient Viewer and Data Quality Checker

[![Tests](../../actions/workflows/tests.yml/badge.svg)](../../actions/workflows/tests.yml)

A Python desktop app (Tkinter) and command-line tool that browse patients on a FHIR server and report data quality problems: missing fields, implausible values, mixed ID schemes, duplicate-record candidates and test-looking names.

> **Learning project. It reads public test data only, is read-only, has no authentication or audit logging, and is not for clinical use. Never point it at real patient data.**

It targets the public [HAPI FHIR test server](https://hapi.fhir.org/baseR4) (FHIR R4) by default. Any FHIR R4 server can be used with `--server` on the command line.

<!-- SCREENSHOTS: save the images in docs/screenshots/ with these names, then delete this line and the two comment markers.
## Screenshots

| Patient record | Find patients with data | Data quality report |
|---|---|---|
| ![A patient record](docs/screenshots/record.png) | ![Find results with flagged rows](docs/screenshots/find.png) | ![The data quality report](docs/screenshots/quality.png) |
-->

## What it does

- **Search** patients by name.
- **Find patients that actually have data**: conditions, vital signs, medication requests, medication statements or allergies. It uses exactly the same definitions as the record view, so a patient listed under "Vital signs" will show vitals when opened. It ignores records marked `entered-in-error`, and it checks each page's patients **while scanning**, so references to patients that don't exist cannot use up the quota: it keeps going until it has enough patients that really exist (or runs out of records, or reaches a limit). It reports how many references were dangling, how many patients could not be checked at all, and **why it stopped** if a limit ended the scan (the record limit, or the request budget when a server sends short pages). The request budget scales with `--max-records`, with a hard cap so it cannot hammer a shared server. On the public sandbox most patients have no clinical records.
- **Flag records with no information.** Patients in every list are marked `empty record` (nothing at all) or `sparse: only name` (at most one of name, gender, birth date, identifier), and greyed or amber in the window. The record view adds a banner when the demographics are empty or sparse, or when there are no clinical records, and flags individual entries that carry no information (`[no information]`) or no measured value (`[no value]`).
- **Show a patient's record:** conditions, medications (prescribed and patient-reported), allergies and recent vital signs. Records marked `entered-in-error` are hidden and counted.
- **Run a data quality report** over a sample of patients, or over every patient matching a name.

## Quick start (Windows)

Needs Python with Tkinter (included in the python.org installer) and the `requests` package. Needs Python 3.9 or newer (the tests have been run on 3.9, 3.10 and 3.13, and run automatically on GitHub for every change).

```
py -m pip install -r requirements.txt
py -m fhir_viewer
```

Run these from the repository root (the folder that contains the `fhir_viewer` folder).

## Command line

The window and the command line share the same code.

```
py -m fhir_viewer.cli search smith
py -m fhir_viewer.cli record 18759
py -m fhir_viewer.cli find vitals          (condition, vitals, medication-request, medication-statement, allergy)
py -m fhir_viewer.cli quality --name david --size 300
py -m fhir_viewer.cli --server https://example.org/fhir search smith
```

Network, server and input problems (a blank name, a malformed ID) are reported as a short message and exit code 1, not a traceback. A missing dependency gets the same clear message from the window, the command line and any module that needs it; `--help` works even without `requests`.

## Running the tests

```
py -m unittest discover -s tests -t . -v
```

The suite (about 320 tests) uses a scripted fake HTTP session and a small in-memory FHIR server (`tests/fake_server.py`), so it needs no network. It covers date and name parsing (partial dates, leap days, time zones, malformed fields), Observation value types, the information flags, the data quality rules, duplicate grouping, paging and its boundary cases, misbehaving servers (oversized pages, paging loops, huge bodies), the Find logic and its stop reasons, error mapping, the background runner's channels, report formatting, the CLI, and the window's sequencing logic (with stand-in widgets, so it runs without a display). The missing-dependency behaviour is tested in real subprocesses with `requests` and `tkinter` genuinely blocked. Bugs fixed during development have regression tests; the main ones were checked by re-introducing the bug and confirming a test fails. Two tests open a real window; they are skipped automatically where Tkinter or a display is unavailable.

## Checking against a live server

`tests/test_contract.py` states facts that must be true of *any* FHIR server (every listed patient really exists, "find" and the record view agree, the quality report is internally consistent). It always runs against the in-memory server. To run the very same checks against the public sandbox:

```
Windows (cmd):         set FHIR_LIVE=1
Windows (PowerShell):  $env:FHIR_LIVE = "1"

py -m unittest tests.test_contract -v
```

Optional settings: `FHIR_BASE` (another FHIR R4 server) and `FHIR_NAME` (a surname that exists on it; the default is `smith`). A network failure **skips** a live test instead of failing it, and a failure means a real finding. The checks avoid assuming anything about the server's data, but a shared sandbox changes over time, so a one-off failure is worth re-running before drawing conclusions. All six checks passed against the public HAPI R4 server on 5 December 2026. The sandbox changes all the time, so that result describes the server on that day.

## How the code is organized

Each layer depends only on the ones listed before it:

| Module | Responsibility | Pure? |
|---|---|---|
| `errors.py` | Typed errors (network, HTTP status, bad format) and friendly messages with hints | yes |
| `parsing.py` | Reading FHIR JSON: dates, ages, names, codes, observations, medications, conditions, allergies | yes |
| `quality.py` | Data quality rules, duplicate matching, placeholder detection | yes |
| `client.py` | HTTP, paging, safety checks. Knows nothing about patients | no (network) |
| `services.py` | Use cases: search, find, sample, load a record (parallel section loading) | no (network) |
| `async_runner.py` | Background threads plus stale-answer protection. No GUI code | no (threads) |
| `reports.py` | Turns results into styled text, shared by the window and the CLI | yes |
| `ui.py`, `cli.py` | The Tkinter window and the command line: thin wiring only | no |

Keeping parsing, quality rules and formatting free of network and GUI code is what makes them testable with plain data.

## Data quality checks

| Check | Rule | Known limits |
|---|---|---|
| Core demographics | A name, a valid gender (male, female, other, unknown) and a usable birth date | Only these fields. It does **not** check clinical records or code validity, so it is not called "complete records" |
| Birth dates | Flags unreadable or impossible dates (e.g. 1990-02-31), future dates, and ages over 120. Year-only or year-month dates are legal in FHIR and reported separately, not as errors | Age over 120 uses the youngest age the partial date allows |
| Identifiers | Style of each resource ID (numeric, UUID, other text, **missing** when there is no id, **invalid** when it is not a string); patients with no business identifier that has a value | A mix of styles hints at different sources but does not prove it |
| Records with little or no information | **Empty:** no name, gender, birth date, identifier or other details (generated narrative and `meta` don't count). **Sparse:** at most one of name, gender, birth date, identifier. A birth date counts as present even if unreadable, since that is checked separately | Says nothing about clinical records, and a name-only record may still be a real person |
| Duplicate candidates | Evidence is graded. **High:** a shared identifier (with a system), or the same name and birth date. **Medium:** a similar name with the same birth date (accents, case, word order, middle names, small typos), or the same name with day and month swapped. Pairs with two different definite genders are rejected, and counted once in every check | Candidates for review, not proof. No phonetic matching, and records with partial birth dates are not matched. Common names can match by chance. See "How groups are formed" below |
| Test-looking names | Whole-word matches (test, demo, dummy, sample...), digits, and "John/Jane Doe". Every flag shows its reason and examples | Conservative on purpose, so real surnames like Testa are not flagged. It misses some junk |
| Resource-level checks | Wrong resource type, missing id, identifier entries with no value | Basic sanity only, not FHIR profile validation (use a server's `$validate`) |

The report always states its scope (all matches, or the first part of the server's results), and adds caveats such as small samples and non-random samples.

## How duplicate groups are formed

Confidence is never inherited from a different pair of records:

- **High groups** are built from high evidence only. Transitivity is safe there, because linked records share the same key or identifier.
- **Medium evidence never merges two high groups.** Those links are only counted ("weaker links between separate high-confidence groups were not used to merge them"). A record linked to a high group by medium evidence alone is listed as *also possibly the same person*, and is not counted as a member.
- **Medium groups** are built only from records that are in no high group, and only as cliques (every pair directly linked). If A resembles B and B resembles C but A does not resemble C, they are reported as two pairs, not as one chain that drags A and C together.
- **Gender conflicts** reject a would-be match in every check, and each rejected pair is counted once. A pair that is also linked by a shared identifier is not reported as ignored.

## Design decisions worth knowing

- **Completeness is known, not guessed.** Paging reports whether the server has more results, so "all 40 patients" is only claimed when that is true, including when exactly the requested number exist.
- **Partial dates are handled, not assumed away.** Ages from year-only birth dates are shown as a range (e.g. 28-29).
- **Names respect `use` and period.** An official or usual name beats an old, maiden or expired one; titles and suffixes are shown but ignored when matching; the free-text field is a fallback; matching normalizes accents and works for non-Latin scripts such as Arabic.
- **One timestamp for display and sorting.** Vitals show and sort by the same field, and mixed time zones are compared correctly.
- **Condition dates say what they are.** "onset" and "recorded" are different and labelled differently.
- **Blood pressure is combined only when it is safe**: the LOINC systolic and diastolic codes are present and the units match. Otherwise each part is listed.
- **Paging links are only followed on the same server**, so a malformed or hostile response cannot send the app elsewhere. A server whose `next` links go round in circles is detected and stopped, and a single response larger than 20 MB is refused rather than read. A server that ignores `_count` and sends everything in one page is handled: the result is trimmed and reported as incomplete, because more is known to exist.
- **Errors are typed.** A timeout, a 404, a rate limit and malformed JSON each produce a different message with a suggestion.
- **Stale answers are dropped, per kind of action.** Searches and "find" share one channel; opening a record or running a quality report share another. A newer search replaces an older search (so a slow, old search can no longer overwrite what you typed last), and a newer record replaces an older record, but a search does **not** cancel a record you asked for in the meantime.
- **A failed search is reported in the status bar**, not in the record pane, so it cannot wipe out the record you are reading.
- **One identity function for deduplication.** Resources are identified by type and id; ones with no usable id are identified by their content, so a server repeating a page of id-less records is still caught.
- **IDs and names are validated.** A patient ID such as `1/_history/2` is refused before any request is made, and a blank name search is refused instead of listing arbitrary patients.
- **Malformed data cannot crash the analysis.** A list or number where a string belongs (in `gender`, `name.use`, a resource `id`) is treated as invalid data, not an error.
- **One failing section does not break the rest** of a patient's record.
- **AllergyIntolerance points at the patient with `patient`, not `subject`.** The "find patients with data" feature handles both.
- **Find and the record view share one list of record types**, and a test checks they send identical searches, so they cannot silently drift apart.
- **The banner never over-claims.** "No clinical records on file" is only shown when every section loaded, none was cut short, and nothing was found.

## Example output

Generated from synthetic patients (not from any server) to show the format:

```
Data quality report
Scope: 24 patients from the server (most recently updated first; more exist)

Core demographics
  • Complete (a name, a valid gender, and a usable birth date): 19 (79%)

Missing fields
  • No name: 2 (8%)
  • No gender: 4 (17%)
  • No birth date: 2 (8%)

Records with little or no information
  • Empty (no name, gender, birth date, identifier or other details): 1 (4%)
  • Sparse (at most one of name, gender, birth date, identifier): 2 (8%)
    e.g. (no name) (ID 300): empty record
    e.g. (no name) (ID 301): sparse: only birth date
    e.g. Fatima Zahrani (ID 302): sparse: only name

Implausible values
  • Gender outside FHIR's allowed values: 0 (0%)
  • Birth date unreadable or impossible: 1 (4%)
  • Birth date in the future: 1 (4%)
  • Birth date has year or month only (legal in FHIR, so not an error): 1 (4%)

Identifiers
  • Resource ID is numeric: 23 (96%)
  • Resource ID is UUID: 1 (4%)
  • No business identifier with a value (e.g. an MRN): 11 (46%)

Resource-level checks
  • No problems found (basic checks only; this is not full FHIR validation)

Possible duplicates (candidates for review, not proof)
  3 groups covering 6 patients (25%); 3 high confidence, 0 medium
  • Layla Haddad, born 1988-03-14: 2 records; evidence: shared identifier; same name and birth date; high confidence (IDs 100, 202)
  • Mina Park, born 1979-05-05: 2 records; evidence: same name and birth date; high confidence (IDs 106, 203)
  • Yusuf Rahman, born 1966-02-24: 2 records; evidence: same name and birth date; high confidence (IDs 103, 200)
      also possibly the same person (weaker evidence, not counted): Yusuf James Rahman (ID 201), similar name, same birth date
  2 pairs with the same name and birth date ignored because their genders differ

Names that look like test data
  • Contains the word 'test': 1 (4%)
  • Generic placeholder name: 1 (4%)
    e.g. Test Patient1 (ID 206): contains the word 'test'
    e.g. John Doe (ID 207): generic placeholder name
  ... (then "What this does not check" and "Read this with care")
```

## Limitations

- Public sandbox data is shared, generated and experimental. Results describe that server on that day, not real health data.
- Samples are the first part of the server's results (newest first), not random samples.
- The duplicate and test-name checks are heuristics.
- Clinical linkage (whether patients have any records), code validity and profile conformance are not checked.
- Medication administrations and dispenses are not shown, and observations are limited to the vital-signs category (so a patient with only lab results shows no vitals).
- Duplicate matching compares records inside blocks (same identifier, birth date, or name and year), so it stays fast but cannot find a duplicate whose name, birth date and identifiers all differ.
- The 20 MB response limit and the paging-loop guard protect against misbehaving servers; they are defensive checks, not a substitute for trusting the server you point it at.
- The window's layout has not been checked on every platform. Its logic is tested without a display; how it looks needs a person.
- Live-server behaviour is covered by `tests/test_contract.py` when you run it (see above), not by the default test run or the automatic checks on GitHub.
- "Find patients with..." lists the first patients the server returns, ranked by how many records they have among those scanned. It is not a complete census of the server.
- Read-only, no authentication (SMART on FHIR would be the next step for a real system).
- The window itself is checked by hand and by an optional smoke test, and has only been used on Windows. macOS and Linux are untested.

## Troubleshooting

- **`The 'requests' package is not installed`:** run `py -m pip install -r requirements.txt`. The window, the command line and the library all show the same message.
- **`Tkinter ... is not available`:** reinstall Python from python.org with the "tcl/tk and IDE" option ticked (on Linux, install `python3-tk`). The command line works without it.
- **`No module named fhir_viewer`:** you are not in the repository root. `cd` to the folder that contains the `fhir_viewer` folder.
- **Slow or failing searches:** the public server is shared and can be slow or briefly offline. The status bar and the right-hand panel say what went wrong.

## Credits

Data comes from the public [HAPI FHIR test server](https://hapi.fhir.org). I don't own or vouch for that data.

## License

MIT. See [LICENSE](LICENSE).
