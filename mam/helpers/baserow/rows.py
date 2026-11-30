"""Media rows a file was linked to that no longer exist in Baserow (a person deleted them)."""

from __future__ import annotations

import logging

from mam.helpers.local_db import models as m

log = logging.getLogger(__name__)


def gone_rows(record: m.MediaFile) -> set[int]:
    return set((record.meta or {}).get("gone_rows") or [])


def forget_row(record: m.MediaFile, row_id: int) -> None:
    """Unlink the file from a deleted row and never try that row again. Also refreshes the
    cached media table, so no other file is matched to it."""
    from mam.tools.renamer.knowledge import preload_reference

    log.warning("Baserow row %s no longer exists; file %s is unlinked from it", row_id, record.id)
    record.meta = {**(record.meta or {}), "gone_rows": sorted(gone_rows(record) | {row_id})}
    if record.baserow_row_id == row_id:
        record.baserow_row_id = None
    preload_reference()
