import zipfile

from mam.helpers.vedabase import VerseRef
from mam.helpers.vedabase.corpus import cached_verses
from mam.helpers.vedabase.epub import import_books, parse_heading

PAGE = """<html><body>
<section class="verse-page"><h1 class="verse-heading">{h}</h1>
<div class="sanskrit-verse"><blockquote class="verse">उद्धरेदात्मनात्मानं</blockquote>
<blockquote class="verse">uddhared ātmanātmānaṁ\\<br/>nātmānam avasādayet</blockquote></div>
<div class="synonyms-section"><p><em>uddharet</em>-one must deliver;
<em>ātmanā</em>-by the mind;</p></div>
<div class="translation-section">
<p class="translation-body">TRANSLATION A man must elevate himself.</p></div>
<div class="purport-section"><p>The word self.</p></div></section></body></html>"""


def test_parse_heading():
    assert parse_heading("BG", "6.5") == VerseRef("BG", (6, 5))
    assert parse_heading("SB", "3.1.1") == VerseRef("SB", (3, 1, 1))
    assert parse_heading("CC", "madhya.1.1") == VerseRef("CC", (1, 1), "Madhya")
    assert parse_heading("BG", "1.16-18") == VerseRef("BG", (1, 16))
    assert parse_heading("CC", "0a") is None
    assert parse_heading("BG", "Preface") is None


def test_import_books(tmp_path, monkeypatch):
    monkeypatch.setenv("MAM_HOME", str(tmp_path / "home"))
    with zipfile.ZipFile(tmp_path / "bg.epub", "w") as zf:
        zf.writestr("EPUB/chapter-6.xhtml", PAGE.format(h="6.5"))
        zf.writestr("EPUB/intro.xhtml", "<html><body><p>hello</p></body></html>")
    counts = import_books(tmp_path)
    assert counts["BG"] == 1
    ((ref, verse),) = cached_verses("BG")
    assert ref == VerseRef("BG", (6, 5))
    assert verse.translation == "A man must elevate himself."
    assert verse.devanagari.startswith("उद्धरे")
    assert "nātmānam avasādayet" in verse.transliteration
    assert verse.synonyms[0] == ["uddharet", "one must deliver"]
    assert import_books(tmp_path)["BG"] == 0  # already cached


def test_not_found_entry_is_replaced(tmp_path):
    from mam.helpers.local_db import models as m
    from mam.helpers.local_db.db import session_scope

    with zipfile.ZipFile(tmp_path / "bg.epub", "w") as zf:
        zf.writestr("EPUB/c.xhtml", PAGE.format(h="6.5"))
    url = "https://vedabase.io/en/library/bg/6/5/"
    with session_scope() as s:
        s.add(m.VedabaseCache(url=url, status=404, data=None))
    assert import_books(tmp_path)["BG"] == 1
    assert len(cached_verses("BG")) == 1
