"""The chanted verse heard again as Hindi (real pieces of SB 3.1.21, 2008)."""

from mam.helpers.transcriber import Segment, Transcript
from mam.helpers.vedabase import Verse, VerseRef
from mam.tools.class_discoverer import chant
from mam.tools.class_discoverer import tool as discoverer
from mam.tools.class_discoverer.match import SANSKRIT_CONFIRM_SHARE, match_sanskrit

SB_3_1_21 = Verse(
    transliteration="tatrātha śuśrāva suhṛd-vinaṣṭiṁ\nvanaṁ yathā veṇuja-vahni-saṁśrayam\n"
    "saṁspardhayā dagdham athānuśocan\nsarasvatīṁ pratyag iyāya tūṣṇīm",
    translation="At the place of pilgrimage at Prabhāsa he came to know that all his relatives "
    "had died on account of violent passion.",
)
# what Whisper wrote for these pieces when told they are Hindi
HEARD = [
    (34.9, 52.0, "तात्राता सुष्वा सुरिद्विनस्तिम वानम्यतावे नुझ्यवानिसंस्रयं"),
    (52.7, 61.0, "संस्पर्सदाया दग्दमात्थानु सुचं"),
    (61.8, 69.0, "सरस्वातिंप्रच्यक्यायतुष्णिंग"),
    (70.2, 76.0, "In the place of Prabhasa, he discovered that his enemies were dead."),
    (154.4, 159.0, "Hare Krishna, Hare Krishna, Krishna Krishna, Hare Hare"),
]


def transcript() -> Transcript:
    return Transcript(
        segments=[
            Segment(25.0, 33.6, "We are reading from Srimad Bhagavatam, third canto"),
            Segment(55.0, 57.0, "Sarasvatham atanusucham"),
            Segment(57.0, 61.2, "Sarasvatham atanusucham"),
            Segment(69.9, 70.1, "Sarasvatham atanusucham"),
            Segment(70.2, 76.0, "In the place of Prabhasa, he discovered"),
        ],
        language="en", engine="x", engine_version=None, model="x", model_hash=None, backend="x",
    )  # fmt: skip


def test_the_hindi_hearing_confirms_the_verse():
    share, at = match_sanskrit(SB_3_1_21, chant.as_segments(HEARD))
    assert share >= 0.7 > SANSKRIT_CONFIRM_SHARE
    assert at is not None


def test_recognised_pieces_are_written_as_the_verse():
    got, written = chant.restore(transcript(), [SB_3_1_21], HEARD)
    text = [s.text for s in got.segments]
    assert written == 3
    assert text[0].startswith("We are reading")
    assert text[1].startswith("tatrātha śuśrāva")
    assert text[2] == "saṁspardhayā dagdham athānuśocan"
    assert text[3] == "sarasvatīṁ pratyag iyāya tūṣṇīm"
    assert text[4].startswith("In the place of Prabhasa")
    assert "Sarasvatham atanusucham" not in text


def test_talk_and_the_maha_mantra_are_not_verse_lines():
    assert chant.verse_lines(HEARD[3][2], [SB_3_1_21]) is None
    assert chant.verse_lines(HEARD[4][2], [SB_3_1_21]) is None
    assert chant.restore(transcript(), [SB_3_1_21], HEARD[3:])[1] == 0


class Pages:
    def fetch(self, ref: VerseRef):
        return SB_3_1_21 if ref.what == "SB-3-1-21" else None


def test_discover_confirms_the_announced_verse_by_the_second_hearing():
    heard = transcript()
    heard.segments[
        0
    ].text = "We are reading from Srimad Bhagavatam third canto, first chapter, text number 21"
    ref = VerseRef.from_what("SB-3-1-21")
    data = discoverer.discover(heard, ref, Pages(), lambda start: HEARD)
    assert data["found"]["confirmed"] and data["found"]["match"]["sanskrit"] >= 0.7
    assert discoverer.write_chant(heard, data, data["chant_pieces"], Pages()) == 3


def test_nothing_is_written_for_an_unconfirmed_verse():
    data = {"found": {"confirmed": False, "what": "SB-3-1-21"}, "file": None}
    assert discoverer.write_chant(transcript(), data, HEARD, Pages()) == 0
