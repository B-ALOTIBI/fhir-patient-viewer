"""FHIR Patient Viewer: browse a FHIR server and check the quality of its patient data.

Layers (each only depends on the ones above it in this list):
    config        shared constants (no third-party imports)
    deps          one way to detect and explain missing dependencies
    record_kinds  the record types shared by "find" and the record view
    errors        typed errors + user-friendly messages
    parsing       pure functions that read FHIR JSON
    quality       pure data quality analysis
    client        HTTP, paging, safety checks (no FHIR meaning)
    services      FHIR use-cases built on the client
    async_runner  background work + stale-answer protection (no GUI code)
    reports       pure formatting of results into styled text pieces
    ui / cli      the Tkinter window and the command line
"""
__version__ = "2.3.0"
