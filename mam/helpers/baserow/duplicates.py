"""Duplicate media rows in Baserow: find candidates and merge them (decided 2026-11-30).

A candidate group is two or more rows on the same date that are probably one recording: the
same verse tag, or mostly the same title words. A different verse or a different place counts
against it. Nothing is merged automatically: a person picks the row to keep.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from mam.config import Settings
from mam.errors import BaserowError
from mam.helpers.baserow.client import SELECT_TYPES, BaserowClient
from mam.helpers.baserow.merge import _plain, is_empty
from mam.helpers.local_db import models as m
from mam.helpers.local_db.db import session_scope

log = logging.getLogger(__name__)

TOOL = "baserow-dedupe"
TITLE_OVERLAP = 0.5  # share of shared title words (of all words used by either title)
SKIP_TYPES = {"file", "link_row"}  # not merged: they would need their own rules
SKIP_FIELDS = {"id", "order"}


@dataclass
class Group:
    date: str
    rows: list[Any]  # MediaRow
    why: list[str] = field(default_factory=list)


def _tokens(title: str | None, stop: set[str], places: set[str]) -> set[str]:
    from mam.tools.renamer.knowledge import norm_key

    return {
        t
        for t in norm_key(title or "").split()
        if t not in stop and t not in places and not t.isdigit()
    }


def _same(a: Any, b: Any, stop: set[str], places: set[str]) -> str | None:
    """Why two rows of one date look like one recording, or None."""
    ta, tb = (a.tag or "").strip(), (b.tag or "").strip()
    if ta and tb and ta != tb:
        return None  # different verses are different recordings
    if a.place and b.place and a.place != b.place:
        return None
    if ta and ta == tb:
        return "same verse"
    wa, wb = _tokens(a.title, stop, places), _tokens(b.title, stop, places)
    if wa and wb and len(wa & wb) / len(wa | wb) >= TITLE_OVERLAP:
        return "same title words"
    return None


def find_groups(ref: Any) -> list[Group]:
    """Candidate duplicate groups in the portal's copy of the media table (rows on one date
    that are linked by 'same verse' or 'same title words')."""
    from mam.tools.renamer.resolve import TITLE_STOPWORDS

    stop = set(TITLE_STOPWORDS)
    places = set(ref.places)
    groups: list[Group] = []
    for day, rows in sorted(ref.media_by_date.items()):
        if len(rows) < 2:
            continue
        parent = {r.id: r.id for r in rows}

        def root(i: int, parent: dict[int, int] = parent) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        reasons: dict[int, set[str]] = {}
        for i, a in enumerate(rows):
            for b in rows[i + 1 :]:
                why = _same(a, b, stop, places)
                if why:
                    parent[root(a.id)] = root(b.id)
                    reasons.setdefault(a.id, set()).add(why)
                    reasons.setdefault(b.id, set()).add(why)
        clusters: dict[int, list[Any]] = {}
        for r in rows:
            clusters.setdefault(root(r.id), []).append(r)
        for members in clusters.values():
            if len(members) > 1:
                why = sorted({w for r in members for w in reasons.get(r.id, ())})
                groups.append(Group(day, sorted(members, key=lambda r: r.id), why))
    return groups


def fill_values(client: BaserowClient, keep: dict[str, Any], other: dict[str, Any]) -> dict:
    """What the row to keep gets from the other row: only its empty fields (the merge policy
    of `update_row` also unions multiple selects and appends notes)."""
    fields = client.fields(client.media_table)
    values: dict[str, Any] = {}
    for name, value in other.items():
        spec = fields.get(name)
        if spec is None or not spec.writable or spec.type in SKIP_TYPES or name in SKIP_FIELDS:
            continue
        value = _plain(value)
        if is_empty(value):
            continue
        if spec.type in SELECT_TYPES:
            wanted = value if isinstance(value, list) else [value]
            if not all(v in spec.options for v in wanted):
                continue  # not an option of this column
        values[name] = value
    return values


def merge(settings: Settings, keep_id: int, remove_ids: list[int]) -> dict[str, int]:
    """Merge the other rows into `keep_id`: its empty fields are filled from them, the files of
    the portal that pointed at them now point at it, and they are deleted. Every step is in the
    write log (the delete keeps the whole row, so it can be restored by hand). Needs the writes
    switch on."""
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    remove_ids = [r for r in dict.fromkeys(remove_ids) if r != keep_id]
    if not remove_ids:
        raise BaserowError("Nothing to merge: choose at least one other row")
    if not baserow_writes_enabled():
        raise BaserowError("The Baserow writes switch is off. Switch it on to merge rows.")
    filled = deleted = 0
    with BaserowClient(settings) as client:
        table = client.media_table
        for rid in remove_ids:
            other = client.get_row(table, rid)
            keep = client.get_row(table, keep_id)
            values = fill_values(client, keep, other)
            note = f"Merged from duplicate row {rid}."
            values["notes"] = f"{values['notes']}\n{note}" if values.get("notes") else note
            result = client.update_row(table, keep_id, values, tool=TOOL, dry_run=False, merge=True)
            filled += len(result.payload)
            client.delete_row(table, rid, tool=TOOL, dry_run=False)
            deleted += 1
            with session_scope() as s:
                for rec in s.query(m.MediaFile).filter(m.MediaFile.baserow_row_id == rid):
                    rec.baserow_row_id = keep_id
    return {"filled": filled, "deleted": deleted}
