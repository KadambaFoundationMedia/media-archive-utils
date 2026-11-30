"""Shared exception types."""


class MamError(Exception):
    """Base class for expected, user-reportable errors."""


class ReadOnlyViolation(MamError):
    """Raised when code tries to write below a folder that holds originals."""


class CorruptedMedia(MamError):
    """Raised when a media file cannot be probed or decoded."""


class BaserowError(MamError):
    """Raised when Baserow rejects a request or a write fails validation."""


class BaserowRowMissing(BaserowError):
    """The row asked for is not (or no longer) in the table, e.g. a person deleted it."""


class VedabaseError(MamError):
    """Raised when vedabase.io cannot be reached or answers unexpectedly."""


class JobCancelled(MamError):
    """Raised inside a running job at a safe point when the operator pressed Stop."""
