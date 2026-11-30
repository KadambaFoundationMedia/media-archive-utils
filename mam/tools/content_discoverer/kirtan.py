"""The kirtan split off a class learns which class it was sung before.

The Kirtan splitter often runs before any verse is known, so the kirtan's title is only the
mantra (`Jaya-radha-madhava`). Once the content discoverer knows the class verse, the kirtan
gets `Jaya-radha-madhava - Class on BG 2.51` (tools/renamer/SPECS.md, "Baserow title"), in its
local record and in its own Baserow row (decided 2026-11-30).
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.config import Settings
from mam.errors import BaserowError
from mam.helpers.local_db import models as m
from mam.helpers.vedabase import VerseRef
from mam.tools.renamer.titles import kirtan_title

TOOL = "content-discoverer"


def find_split(session: Session, record: m.MediaFile) -> tuple[m.MediaFile, str] | None:
    """The kirtan split off this class and its mantra. `record` is the class: the split row
    itself, or the class audio of a video (then the video holds the split)."""
    holder = record
    if record.derivation == "class" and record.parent_id:
        holder = session.get(m.MediaFile, record.parent_id)
    mantra = ((holder.meta or {}).get("split") or {}).get("mantra")
    if not mantra:
        return None
    kirtan = session.scalar(
        select(m.MediaFile)
        .where(m.MediaFile.parent_id == holder.id, m.MediaFile.derivation == "kirtan")
        .order_by(m.MediaFile.id.desc())
    )
    return (kirtan, mantra) if kirtan is not None else None


def _says_only_the_mantra(title: object, mantra: str) -> bool:
    """True for an empty title, the mantra alone, or an earlier `<mantra> - Class on <verse>`;
    anything else is a person's title."""

    def fold(text: str) -> str:
        return " ".join(re.split(r"[\s\-]+", text.lower())).strip()

    old = fold(str(title or ""))
    return not old or old == fold(mantra) or old.startswith(f"{fold(mantra)} class on ")


def update_kirtan_title(
    session: Session, record: m.MediaFile, ref: VerseRef | None, settings: Settings
) -> str | None:
    """Give the split kirtan its class. Returns a sentence for the job result, or None when
    there is nothing to say. The Baserow row follows the "Baserow writes" switch, and a title a
    person wrote is never replaced. A Baserow problem is reported, never raised."""
    from mam.helpers.baserow import BaserowClient
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    found = find_split(session, record) if ref is not None else None
    if found is None:
        return None
    kirtan, mantra = found
    title = kirtan_title(mantra, ref.what)
    if title == mantra:
        return None
    row_id, kirtan_id = kirtan.baserow_row_id, kirtan.id
    # The Baserow write log is written through its own session: hold no lock (see write_content).
    session.commit()
    if not row_id:
        kirtan.title = title
        return f"Kirtan entry: title '{title}' kept with the file (it has no Baserow row)."
    try:
        with BaserowClient(settings) as client:
            old = client.get_row(client.media_table, row_id).get("title")
            if not _says_only_the_mantra(old, mantra):
                return f"Kirtan entry: row {row_id} keeps its own title '{old}'."
            if old == title:
                kirtan.title = title
                return None
            result = client.update_row(
                client.media_table,
                row_id,
                {"title": title},
                tool=TOOL,
                media_file_id=kirtan_id,
                dry_run=not baserow_writes_enabled(),
                overwrite=frozenset({"title"}),
            )
    except BaserowError as exc:
        return f"Kirtan entry not updated: {exc}. Run the Content discoverer again to retry."
    kirtan.title = title
    if result.dry_run:
        return f"Kirtan entry: title '{title}' logged only (Baserow writes are off)."
    return f"Kirtan entry: title '{title}' written (row {row_id})."
