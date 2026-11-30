"""Where to listen again: only around the places where a cut is decided (invented speech)."""

from mam.helpers.transcriber import Segment
from mam.tools.class_trimmer import focus, listen
from mam.tools.class_trimmer.sections import detect_sections
from tests.test_class_trimmer_anchors import (
    DURATION,
    END,
    PURPORT,
    VERSE,
    opening,
    piece,
)
from tests.test_class_trimmer_listen import signal


def spread(parts, shift):
    """The same class with its parts further apart, as in a real recording."""
    return [piece(p.start + shift(p.start), p.end + shift(p.start), p.text) for p in parts]


def long_class(**swap):
    # repetitions of 5 minutes, a purport of 5 minutes before the oblations
    def shift(t):
        return 600.0 if t >= 300 else (300.0 if t >= 180 else 0.0)

    middles = [piece(t, t + 8.0, "dhanim barola repeated by everyone") for t in (230.0, 300.0)]
    middles += [
        piece(t, t + 20.0, "and the story goes on for a good while with more of it to tell")
        for t in (650.0, 720.0, 790.0)
    ]
    return sorted([*spread(opening(**swap), shift), *middles], key=lambda p: p.start)


def segments(parts, end=END):
    return [Segment(p.start, p.end, p.text) for p in [*parts, *end]]


def covered(wanted, t):
    return any(a <= t <= b for a, b in wanted)


def wanted_for(parts, end=END, verses=(VERSE,), announce_at=33.0):
    return focus.wanted(
        segments(parts, end), DURATION, verses=list(verses), announce_at=announce_at
    )


def test_every_boundary_is_listened_to_and_the_middles_are_not():
    parts = long_class()
    wanted = wanted_for(parts)
    # mantra, introduction, verse, its return; synonyms, translation, purport; oblations; end
    for t in (10.0, 33.0, 60.0, 87.0, 500.0, 520.0, 539.0, 905.0, 950.0, 956.0, 2900.0):
        assert covered(wanted, t), (t, wanted)
    for t in (330.0, 750.0, 1500.0, 2500.0):  # repetitions, purport, class
        assert not covered(wanted, t), (t, wanted)
    assert sum(b - a for a, b in wanted) < 700


def test_synonyms_the_transcript_cannot_place_widen_that_part_only():
    parts = long_class(synonyms=[piece(200.0, 210.0, "so we go through the words now")])
    wanted = wanted_for(parts)
    assert covered(wanted, 330.0)  # anywhere between the verse and the translation
    assert not covered(wanted, 750.0)


def test_oblations_the_transcript_cannot_place_widen_after_the_purport():
    parts = long_class(oblations=[])
    wanted = wanted_for(parts)
    assert covered(wanted, 750.0)
    assert not covered(wanted, 330.0)


def test_without_a_placed_announcement_or_translation_everything_is_listened_to():
    assert wanted_for(long_class(announce=[], translation=[]), announce_at=None) is None
    assert wanted_for(long_class(translation=[], synonyms=[], purport=[PURPORT[1]])) is None
    assert focus.wanted(segments(long_class()), DURATION, verses=None, announce_at=None) is None


def test_the_closing_minutes_are_narrowed_to_the_closing_words():
    wanted = wanted_for(long_class())
    assert covered(wanted, 2903.0) and not covered(wanted, DURATION - listen.END_S + 1)
    silent = wanted_for(long_class(), end=[piece(2990.0, 2996.0, "see you all tomorrow")])
    assert covered(silent, DURATION - listen.END_S + 1)


def test_cover_keeps_whole_pieces_that_touch_a_wanted_stretch():
    spans = [(0.0, 5.0), (6.0, 20.0), (40.0, 45.0), (60.0, 70.0)]
    assert listen.cover(spans, [(18.0, 30.0), (65.0, 66.0)]) == [
        ((6.0, 30.0), [(6.0, 20.0)]),
        ((60.0, 70.0), [(60.0, 70.0)]),
    ]
    assert listen.cover(spans, [(4.0, 7.0), (8.0, 9.0)]) == [
        ((0.0, 20.0), [(0.0, 5.0), (6.0, 20.0)])
    ]


def test_only_the_wanted_pieces_are_transcribed_and_known_ones_not_again():
    audio = signal(60, [(2.0, 4.0), (10.0, 12.0), (30.0, 32.0), (50.0, 52.0)])
    asked = []

    def hear(index, start, end):
        asked.append(round(start))
        return {"segments": [{"text": "word", "start": 0.2, "end": 1.0}]}

    heard = listen.transcribe(audio, [(0.0, 60.0)], hear, wanted=[(9.0, 13.0), (49.0, 53.0)])
    assert asked == [10, 50] and [h.window for h in heard][0][0] <= 10.0
    again = listen.transcribe(
        audio, [(0.0, 60.0)], hear, wanted=None, known=listen.known_pieces(heard)
    )
    assert asked == [10, 50, 2, 30]
    assert [len(h.pieces) for h in again] == [4]


def test_the_sections_are_the_same_when_only_the_boundaries_are_heard():
    parts = long_class()
    segs = segments(parts)
    full = [listen.Heard((0.0, 1200.0), parts), listen.Heard((2850.0, DURATION), list(END))]
    part = focus.restrict(full, wanted_for(parts))
    assert sum(len(h.pieces) for h in part) < sum(len(h.pieces) for h in full)
    a = detect_sections(segs, DURATION, verses=[VERSE], announce_at=33.0, heard=full)
    b = detect_sections(segs, DURATION, verses=[VERSE], announce_at=33.0, heard=part)
    assert [(s.label, round(s.start, 1)) for s in a.sections] == [
        (s.label, round(s.start, 1)) for s in b.sections
    ]
    assert not focus.incomplete(b)


def test_a_missing_part_asks_for_the_rest_to_be_listened_to():
    parts = long_class(synonyms=[piece(200.0, 210.0, "so we go through the words now")])
    det = detect_sections(segments(parts), DURATION, verses=[VERSE], announce_at=33.0)
    assert focus.incomplete(det)


def test_prayers_heard_long_after_the_purport_do_not_place_the_oblations():
    # the transcript dropped the real ones; much later the speaker recites them again
    later = [
        piece(1700.0, 1710.0, "om ajnana timirandhasya jnananjana salakaya"),
        piece(1711.0, 1720.0, "Hare Krishna Hare Krishna Hare Rama Hare Rama"),
    ]
    parts = sorted([*long_class(oblations=[]), *later], key=lambda p: p.start)
    wanted = wanted_for(parts)
    assert covered(wanted, 750.0) and covered(wanted, 905.0), wanted


def test_oblations_found_long_after_the_translation_ask_for_the_rest():
    late = [
        piece(1700.0, 1710.0, "om ajnana timirandhasya jnananjana salakaya"),
        piece(1711.0, 1720.0, "Hare Krishna Hare Krishna Hare Rama Hare Rama"),
    ]
    parts = sorted([*long_class(oblations=[]), *late], key=lambda p: p.start)
    det = detect_sections(segments(parts), DURATION, verses=[VERSE], announce_at=33.0)
    assert det.found["oblations"] and focus.incomplete(det)
