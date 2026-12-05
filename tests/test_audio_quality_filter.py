"""The file list filter for poor audio, and the Baserow write of the score."""

from types import SimpleNamespace

from mam.helpers.audio_quality import Quality
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.manager.queries import FileFilter, list_files
from mam.tools.class_discoverer import tool as cd


def add(session, name: str, quality: dict | None) -> None:
    meta = {"audio_quality": quality} if quality else {}
    session.add(
        m.MediaFile(
            fingerprint=name, size=1, mtime=0.0, kind="audio", original_path=f"/x/{name}", meta=meta
        )
    )


def test_poor_audio_filter_lists_only_marked_files():
    with session_scope() as session:
        add(session, "a.mp3", {"score": 60, "poor": True})
        add(session, "b.mp3", {"score": 90, "poor": False})
        add(session, "c.mp3", None)
        session.flush()
        rows, total = list_files(session, FileFilter.from_params({"audio": "poor"}))
        assert total == 1 and rows[0].original_path == "/x/a.mp3"
        _, everything = list_files(session, FileFilter.from_params({}))
        assert everything == 3


def test_the_filter_stays_in_the_query_args():
    flt = FileFilter.from_params({"audio": "poor"})
    assert flt.query_args()["audio"] == "poor"
    assert "audio" not in FileFilter.from_params({"audio": "x"}).query_args()


def test_no_score_is_written_without_a_baserow_row_or_column(monkeypatch):
    q = Quality(score=70, unclear_share=0.03, poor_stretches=0, poor=False, words=100)
    record = SimpleNamespace(baserow_row_id=None, id=1)
    assert cd.write_quality(record, q, None) == "no Baserow row yet"
