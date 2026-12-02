"""An entry with more than one file says so in the file list and under Details."""

from __future__ import annotations

from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from tests.test_manager import client  # noqa: F401


def add(session, name: str, **fields) -> m.MediaFile:
    fields.setdefault("original_path", f"/x/{name}")
    record = m.MediaFile(fingerprint=name, kind="audio", size=1, mtime=1.0, **fields)
    session.add(record)
    session.flush()
    return record


def seed() -> dict[str, int]:
    with session_scope() as s:
        alone = add(s, "alone.mp3")
        mp3 = add(s, "talk.mp3", meta={"master": {"path": "/p/Class/2015_talk.wav"}})
        add(s, "talk.wav", status="Skipped", meta={"master_of": mp3.id})
        pair = add(s, "pending.mp3")
        add(s, "pending.wav", status="Skipped", meta={"master_of": pair.id})
        split = add(s, "split.mp3", current_name="2015_class.mp3")
        kirtan = add(
            s, "k", original_path=None, parent_id=split.id, derivation="kirtan",
            current_name="2015_kirtan.mp3",
            meta={"master": {"path": "/p/Kirtan/2015_kirtan.wav"}},
        )  # fmt: skip
        gone = add(s, "gone.mp3")
        add(
            s, "g", original_path=None, parent_id=gone.id, derivation="kirtan",
            current_name="removed.mp3", status="Deleted",
        )  # fmt: skip
        return {
            "alone": alone.id, "mp3": mp3.id, "pair": pair.id,
            "split": split.id, "kirtan": kirtan.id, "gone": gone.id,
        }  # fmt: skip


def row(html: str, file_id: int) -> str:
    rows = html.split('<tr class="file-row')[1:]
    return next(r.split("</tr>")[0] for r in rows if f'name="ids" value="{file_id}"' in r)


def details(html: str) -> str:
    block = html.split('<div class="card-header">Details</div>', 1)[1]
    return block.split('id="more-details"')[0]


def test_the_file_list_marks_entries_with_more_than_one_file(client):
    n = seed()
    html = client.get("/?status=__all").text
    assert "multi-file" not in row(html, n["alone"])
    assert "multi-file" not in row(html, n["gone"])
    assert "2 files: MP3, WAV master 2015_talk.wav" in row(html, n["mp3"])
    assert "2 files: MP3, WAV master pending.wav" in row(html, n["pair"])
    assert "3 files: MP3, Kirtan 2015_kirtan.mp3, Kirtan WAV master 2015_kirtan.wav" in row(
        html, n["split"]
    )
    # the refreshed and appended rows carry the mark too
    assert "multi-file" in client.get("/files/rows?status=__all").text
    assert "multi-file" in client.get("/files/more?status=__all").text


def test_the_details_block_lists_the_files_of_an_entry(client, reference):  # noqa: F811
    n = seed()
    block = details(client.get(f"/details/{n['mp3']}").text)
    assert "Files (2)" in block and "WAV master" in block and "2015_talk.wav" in block
    block = details(client.get(f"/details/{n['split']}").text)
    assert "Files (3)" in block and f'href="/details/{n["kirtan"]}"' in block
    assert "Files (" not in details(client.get(f"/details/{n['alone']}").text)
    # a derived file says where it came from
    block = details(client.get(f"/details/{n['kirtan']}").text)
    assert "Part of" in block and f'href="/details/{n["split"]}"' in block


def test_the_page_of_a_derived_file_opens_without_a_name_form(client, reference):  # noqa: F811
    n = seed()
    response = client.get(f"/details/{n['kirtan']}")
    assert response.status_code == 200
    assert 'class="form-section' not in response.text
    assert 'class="form-section' in client.get(f"/details/{n['split']}").text
