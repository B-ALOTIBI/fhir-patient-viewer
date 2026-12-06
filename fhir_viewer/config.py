"""Constants shared by the layers. No third-party imports, so every entry point can use them."""

DEFAULT_BASE_URL = "https://hapi.fhir.org/baseR4"   # public HAPI test server (FHIR R4)
MAX_PAGE_SIZE = 100                  # largest page we ask a server for
MAX_RESPONSE_BYTES = 20 * 1024 * 1024  # refuse to read a single response larger than this
PATIENT_RECORD_LIMIT = 100           # per section of a patient's record
SEARCH_LIMIT = 30                    # patients listed by a name search
FIND_TOP = 20                        # patients listed by "find patients with..."
FIND_MAX_RECORDS = 1000              # most clinical records scanned while looking for them
FIND_EXTRA_PAGES = 2                 # slack on top of ceil(max_records / page size), for short pages
FIND_ABSOLUTE_MAX_PAGES = 200        # politeness cap on requests, whatever max_records says
