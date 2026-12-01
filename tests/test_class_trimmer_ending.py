"""The end of a recording: only real speech counts (applause and invented lines do not)."""

import pytest

from mam.helpers.transcriber import Segment
from mam.tools.class_trimmer import anchors
from mam.tools.class_trimmer.listen import Heard, Piece, Word, windows
from mam.tools.class_trimmer.sections import detect_sections


def voice(*spoken: tuple[float, float], length: int = 400) -> anchors.Voice:
    """Speech during the `spoken` stretches of a 400 s recording, nothing else."""
    return anchors.Voice(
        0.0, [0.9 if any(a <= s < b for a, b in spoken) else 0.01 for s in range(length)]
    )


def talk(*extra: Segment) -> list[Segment]:
    return [Segment(5.0, 200.0, "Today we speak about the mercy of the Lord"), *extra]


def end_of(detection) -> float:
    """Where the kept recording ends."""
    return max(s.end for s in detection.sections if s.keep)


def trim(segments, heard=None, speech=None, duration=300.0):
    return detect_sections(
        segments, duration, verses=None, announce_at=None, heard=heard, voice=speech
    )


# 'Thank you.' written over applause and noise, running past the end of the file
INVENTED = Segment(220.0, 306.0, "Thank you.")


def test_a_made_up_line_over_applause_does_not_keep_the_noise():
    found = trim(talk(INVENTED), speech=voice((5, 200)))
    assert end_of(found) == 202.0  # two seconds after the last real talk
    assert found.sections[-1].label == "ambience" and not found.sections[-1].keep
    assert found.sections[-1].end == 300.0 and found.sure


def test_without_the_voice_measurement_nothing_changes():
    assert end_of(trim(talk(INVENTED))) == 300.0


def test_a_short_call_after_the_talk_counts_and_words_over_applause_do_not():
    heard = [
        Heard(
            (150.0, 300.0),
            [
                Piece(198.0, 200.0, [Word(198.0, 200.0, "soon.")]),
                # one piece: the call, then applause without a pause
                Piece(
                    203.0,
                    220.0,
                    [Word(203.2, 204.0, "Haribol!"), Word(212.0, 213.0, "Thank")],
                ),
            ],
        )
    ]
    found = trim(talk(), heard=heard, speech=voice((5, 200), (203, 204)))
    assert end_of(found) == 206.0


def test_talk_to_the_very_end_is_kept():
    segments = [Segment(5.0, 299.0, "Today we speak about the mercy of the Lord")]
    assert end_of(trim(segments, speech=voice((5, 299)))) == 300.0


def test_a_long_stretch_without_talk_is_shown_to_a_person():
    # singing after the class is not speech either: a person looks before it is cut
    found = trim(talk(), speech=voice((5, 200)), duration=400.0)
    assert end_of(found) == 202.0 and not found.sure
    assert any("after the last talk" in r for r in found.reasons)


def test_nothing_real_heard_at_all_keeps_everything():
    segments = [Segment(220.0, 240.0, "Thank you.")]
    found = trim(segments, speech=voice())
    assert end_of(found) == 300.0 and not found.sure


def test_speech_before_the_measured_end_counts_as_real():
    late = anchors.Voice(250.0, [0.01] * 50)
    made_up = Segment(260.0, 306.0, "Thank you.")
    assert end_of(trim(talk(made_up), speech=late)) == 202.0
    assert late.speech_end(100.0, 200.0) == 200.0
    assert late.speech_end(240.0, 290.0) == 250.0  # only the measured part is judged


def test_a_made_up_closing_over_applause_is_not_the_closing():
    segments = talk(Segment(250.0, 260.0, "Thank you very much."))
    text = anchors.Text(anchors.from_segments(segments))
    assert anchors.closing(segments, text, 300.0) == 260.0
    assert anchors.closing(segments, text, 300.0, voice((5, 200))) is None
    assert anchors.closing(segments, text, 300.0, voice((5, 200), (250, 260))) == 260.0


def test_a_recording_without_a_verse_is_listened_to_at_both_ends():
    assert windows([], 3000.0, announce_at=None, has_verse=False) == [
        (0.0, 240.0),
        (2850.0, 3000.0),
    ]
    assert windows([], 300.0, announce_at=None, has_verse=False) == [(0.0, 300.0)]


def closing_call(text: str) -> list[Heard]:
    """The talk, then a call three seconds later with applause after it (heard again)."""
    call = Piece(203.0, 204.0, [Word(203.0, 204.0, text)])
    return [Heard((150.0, 300.0), [Piece(198.0, 200.0, [Word(198.0, 200.0, "soon.")]), call])]


@pytest.mark.parametrize(
    "heard",
    ["Srila Prabhupada ki jaya!", "Prabhupada ki jai", "Srila Prabhupada kijaya"],
)
def test_the_cut_is_a_second_after_a_closing_call(heard):
    found = trim(talk(INVENTED), heard=closing_call(heard), speech=voice((5, 200), (203, 204)))
    assert end_of(found) == 205.0


def test_a_call_whisper_misheard_still_counts_as_talk():
    # "Srila Prabhupada ki jaya" came out as this: no phrase to recognise, so the usual rule
    found = trim(
        talk(INVENTED),
        heard=closing_call("Kanagamadu Gita!"),
        speech=voice((5, 200), (203, 204)),
    )
    assert end_of(found) == 206.0


def test_a_call_early_in_the_recording_is_no_closing():
    segments = [
        Segment(5.0, 10.0, "Srila Prabhupada ki jaya"),
        Segment(20.0, 200.0, "Today we speak about the mercy of the Lord"),
    ]
    assert end_of(trim(segments, speech=voice((5, 10), (20, 200)))) == 202.0
