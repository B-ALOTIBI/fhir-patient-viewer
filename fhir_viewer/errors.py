"""Error types for talking to a FHIR server, and friendly messages for them.

The client raises these instead of leaking raw `requests` exceptions, so the UI
can tell a timeout from a 404 from a garbled response and say what to try next.
"""
from __future__ import annotations


class FhirError(Exception):
    """Base class for everything that can go wrong talking to the server."""

    def hint(self) -> str:
        return ""


class FhirInputError(FhirError):
    """The caller supplied something unusable (a blank name, a malformed ID)."""

    def hint(self) -> str:
        return ""


class FhirNetworkError(FhirError):
    """Timeout, DNS failure, connection refused..."""

    def hint(self) -> str:
        return ("Check your internet connection and try again. "
                "The public test server can also be slow or briefly offline.")


class FhirHttpError(FhirError):
    """The server answered with an HTTP error status."""

    def __init__(self, status: int, message: str, detail: str = ""):
        super().__init__(message)
        self.status = status
        self.detail = detail

    def hint(self) -> str:
        if self.status in (404, 410):
            return "That record doesn't exist (anyone can delete data on the public sandbox)."
        if self.status == 400:
            return "The server rejected the query. Try a simpler search."
        if self.status == 429:
            return "The server is rate-limiting requests. Wait a minute and try again."
        if self.status >= 500:
            return "The server had a problem. Try again in a few minutes."
        return ""


class FhirFormatError(FhirError):
    """The server answered, but not with something we can read as FHIR."""

    def hint(self) -> str:
        return ("The server's answer wasn't valid FHIR JSON. Try again; if it keeps "
                "happening, the server may be misbehaving.")


def friendly_message(exc: BaseException) -> str:
    """One readable sentence (plus a hint) for any exception."""
    if isinstance(exc, FhirError):
        message = str(exc).rstrip(".")
        if isinstance(exc, FhirHttpError) and exc.detail:
            message += f": {exc.detail.rstrip('.')}"
        hint = exc.hint()
        return f"{message}. {hint}" if hint else f"{message}."
    return f"Unexpected error ({type(exc).__name__}): {exc}"
