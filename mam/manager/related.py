"""The files that belong to one entry: its own file, its WAV master and what was split off it.

Shown as an icon in the file list and as "Files" in the Details block (SPEC.md section 8).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.helpers.local_db import models as m
from mam.helpers.master import GONE, master_info

WAV_MASTER = "WAV master"
DERIVED = {"kirtan": "Kirtan", "class": "Class audio"}


@dataclass(frozen=True)
class EntryFile:
    label: str  # "MP3", "WAV master", "Kirtan"
    name: str
    file_id: int | None = None  # set when the file has a details page of its own


def _name(record: m.MediaFile) -> str:
    return record.current_name or Path(record.original_path or record.processed_path or "").name


def entry_files(session: Session, records: Sequence[m.MediaFile]) -> dict[int, list[EntryFile]]:
    """{file id: its files, itself first} for every record that has more than one file."""
    ids = [r.id for r in records]
    if not ids:
        return {}
    children: dict[int, list[m.MediaFile]] = defaultdict(list)
    for child in session.scalars(
        select(m.MediaFile)
        .where(m.MediaFile.parent_id.in_(ids), m.MediaFile.status.not_in(GONE))
        .order_by(m.MediaFile.id)
    ):
        children[child.parent_id].append(child)
    # a WAV noted as a master but not yet placed next to its MP3
    noted: dict[int, m.MediaFile] = {}
    master_of = m.MediaFile.meta["master_of"].as_integer()
    for wav in session.scalars(
        select(m.MediaFile).where(master_of.in_(ids), m.MediaFile.status.not_in(GONE))
    ):
        noted[wav.meta["master_of"]] = wav

    out: dict[int, list[EntryFile]] = {}
    for record in records:
        name = _name(record)
        files = [EntryFile(Path(name).suffix.lstrip(".").upper() or "File", name)]
        if info := master_info(record):
            files.append(EntryFile(WAV_MASTER, Path(info["path"]).name))
        elif wav := noted.get(record.id):
            files.append(EntryFile(WAV_MASTER, _name(wav)))
        for child in children.get(record.id, []):
            label = DERIVED.get(child.derivation or "", (child.derivation or "File").capitalize())
            files.append(EntryFile(label, _name(child), child.id))
            if info := master_info(child):
                files.append(EntryFile(f"{label} {WAV_MASTER}", Path(info["path"]).name))
        if len(files) > 1:
            out[record.id] = files
    return out


def summary(files: list[EntryFile]) -> str:
    """The icon's tooltip: "2 files: MP3, WAV master 2015_talk.wav"."""
    rest = [f"{f.label} {f.name}" for f in files[1:]]
    return f"{len(files)} files: {', '.join([files[0].label, *rest])}"
