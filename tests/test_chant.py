"""Hearing the Sanskrit (what the Sanskrit speech model wrote for SB 3.1.21, 2008)."""

import json
from pathlib import Path

import numpy as np

from mam.config import REPO_ROOT, get_settings
from mam.helpers.sanskrit_asr import model
from mam.helpers.transcriber import Segment, Transcript
from mam.helpers.vedabase import Verse, VerseRef
from mam.tools.class_discoverer import chant
from mam.tools.class_discoverer import tool as discoverer
from mam.tools.class_discoverer.match import match_translation

SB_3_1_21 = Verse(
    transliteration="tatrātha śuśrāva suhṛd-vinaṣṭiṁ\nvanaṁ yathā veṇuja-vahni-saṁśrayam\n"
    "saṁspardhayā dagdham athānuśocan\nsarasvatīṁ pratyag iyāya tūṣṇīm",
    translation="At the place of pilgrimage at Prabhāsa he came to know that all his relatives "
    "had died on account of violent passion.",
)
OTHER = Verse(
    transliteration="kaccit purāṇau puruṣau svanābhya-\npādmānuvṛttyeha kilāvatīrṇau\n"
    "āsāta urvyāḥ kuśalaṁ vidhāya\nkṛta-kṣaṇau kuśalaṁ śūra-gehe",
    translation="The original Personalities of Godhead, who incarnated at the request of Brahmā.",
)
FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "sanskrit_heard.json").read_text(encoding="utf-8")
)
PRAYERS = chant.load_prayers(
    get_settings().model_copy(
        update={"sanskrit_glossary_path": REPO_ROOT / "docs/references/sanskrit-glossary.json"}
    )
)


def streams(name: str) -> list[chant.Stream]:
    return [chant.Stream.of([tuple(t) for t in tokens], start) for start, tokens in FIXTURE[name]]


def heard(*names: str, start: float = 25.0) -> chant.Heard:
    return chant.Heard([s for n in names for s in streams(n)], [], start)


def transcript() -> Transcript:
    return Transcript(
        segments=[
            Segment(25.0, 33.6, "We are reading from Srimad Bhagavatam, third canto"),
            Segment(55.0, 57.0, "Sarasvatham atanusucham"),
            Segment(57.0, 61.2, "Sarasvatham atanusucham"),
            Segment(76.0, 78.0, "Sarasvatham atanusucham"),
            Segment(90.0, 96.0, "In the place of Prabhasa, he discovered"),
        ],
        language="en", engine="x", engine_version=None, model="x", model_hash=None, backend="x",
    )  # fmt: skip


def test_the_chanted_verse_is_recognised_and_another_verse_is_not():
    share, at = chant.chant_score(SB_3_1_21, streams("verse"))
    assert share >= chant.CHANT_CONFIRM and at is not None
    assert chant.chant_score(OTHER, streams("verse"))[0] < chant.CHANT_CONFIRM
    assert chant.chant_score(SB_3_1_21, streams("talk"))[0] < 0.65  # the noise floor


def test_verse_lines_are_written_where_they_are_heard():
    found = chant.passages_heard(heard("verse", "talk"), [SB_3_1_21], {})
    assert {o.index for o in found} == {0, 1, 2, 3}
    got, written = chant.restore(transcript(), found)
    text = [s.text for s in got.segments]
    assert written == len(found)
    assert "saṁspardhayā dagdham athānuśocan" in text
    assert "Sarasvatham atanusucham" not in text  # also the copy of the loop further on
    assert text[0].startswith("We are reading") and text[-1].startswith("In the place of Prabhasa")
    assert [s.start for s in got.segments] == sorted(s.start for s in got.segments)


def test_the_prayers_before_the_class_are_written():
    found = chant.passages_heard(heard("prayers", "talk"), [], PRAYERS)
    names = {o.passage for o in found}
    assert {"Om ajnana", "Panca-tattva mantra", "Maha-mantra"} <= names
    assert "tasmai śrī-gurave namaḥ" in [o.text for o in found]


def test_talk_gets_no_sanskrit_and_a_lone_short_line_is_not_believed():
    assert chant.passages_heard(heard("talk"), [SB_3_1_21, OTHER], PRAYERS) == []
    lone = chant.Occurrence(5.0, 7.0, 0.9, "p", 0, "he kṛṣṇa karuṇā-sindho", 10)
    partner = chant.Occurrence(8.0, 10.0, 0.7, "p", 1, "dīna-bandho jagat-pate", 10)
    assert chant.believed([lone], {"p": 4}) == []
    assert chant.believed([lone, partner], {"p": 4}) == [lone]


def test_find_reports_where_the_line_is():
    likeness, a, b = chant.find("trsrv", "knmtrsrvpld")
    assert likeness == 1.0 and "knmtrsrvpld"[a:b] == "trsrv"
    assert chant.find("trsrv", "")[0] == 0.0


class Pages:
    def fetch(self, ref: VerseRef):
        return SB_3_1_21 if ref.what == "SB-3-1-21" else None


def announced() -> Transcript:
    got = transcript()
    got.segments[
        0
    ].text = "We are reading from Srimad Bhagavatam third canto, first chapter, text number 21"
    return got


def test_discover_confirms_the_announced_verse_by_its_chanting():
    said = announced()
    ref = VerseRef.from_what("SB-3-1-21")
    listened = heard("verse", "talk", "prayers")
    data = discoverer.discover(said, ref, Pages(), lambda start: listened)
    assert data["found"]["confirmed"]
    assert data["found"]["match"]["sanskrit"] >= chant.CHANT_CONFIRM
    written = discoverer.write_sanskrit(said, data, data["sanskrit_heard"], Pages(), get_settings())
    assert written >= 8
    assert any(s.text.startswith("tatrātha") for s in said.segments)


def test_an_unconfirmed_verse_is_never_written_but_prayers_are():
    data = {"found": {"confirmed": False, "what": "SB-3-1-21"}, "file": None}
    said = transcript()
    discoverer.write_sanskrit(said, data, heard("verse", "prayers"), Pages(), get_settings())
    text = " ".join(s.text for s in said.segments)
    assert "tatrātha" not in text and "tasmai śrī-gurave namaḥ" in text


def test_chanting_far_from_the_announcement_is_no_evidence():
    late = chant.Heard(streams("verse"), [], start=2000.0)
    assert chant.chant_score(SB_3_1_21, late.around(2000.0))[0] == 0.0
    chanted = [(40.0, "tatratha susrava suhrd vinastim vanam yatha venuja vahni samsrayam")]
    assert match_translation(SB_3_1_21, chanted, sanskrit_span=chant.span(None)).sanskrit > 0.3
    assert match_translation(SB_3_1_21, chanted, sanskrit_span=chant.span(2000.0)).sanskrit == 0.0


def test_ctc_decoding_and_front_end():
    pieces = [" na", "mo"]
    rows = np.full((6, 3), -5.0)
    for row, symbol in enumerate([1, 1, 0, 2, 2, 1]):
        rows[row, symbol] = 0.0
    assert model.decode(rows, pieces) == [(0.0, " na"), (0.12, "mo"), (0.2, " na")]
    front = model.Features(
        {"n_fft": 512, "hop_length": 160, "window": [1.0] * 400, "preemphasis": 0.97,
         "mel_filterbank": np.ones((80, 257)).tolist(), "log_guard": 6e-8, "std_epsilon": 1e-5}
    )  # fmt: skip
    noise = np.random.default_rng(0).normal(0, 0.1, 16000).astype("float32")
    assert front(noise).shape == (80, 100)


def test_a_damaged_model_file_is_noticed(tmp_path):
    assert "missing" in (model.problem(tmp_path) or "")
    (tmp_path / model.MODEL).write_bytes(b"x")
    assert "bytes instead" in (model.problem(tmp_path) or "")
