"""Listening to the edges of a class: pauses, windows and the short-piece transcription."""

import numpy as np

from mam.helpers.transcriber import Segment
from mam.tools.class_trimmer import listen

SR = listen.SR


def signal(seconds, loud):
    """Quiet noise with a louder tone in the `loud` stretches (seconds)."""
    rng = np.random.default_rng(1)
    out = rng.normal(0, 0.001, int(seconds * SR))
    for a, b in loud:
        t = np.arange(int((b - a) * SR)) / SR
        out[int(a * SR) : int(a * SR) + len(t)] += 0.3 * np.sin(2 * np.pi * 220 * t)
    return out.astype("float32")


def close(spans, expected, tolerance=0.05):
    assert len(spans) == len(expected), spans
    for got, want in zip(spans, expected, strict=True):
        assert abs(got[0] - want[0]) <= tolerance and abs(got[1] - want[1]) <= tolerance, spans


def test_utterances_are_split_at_pauses_only():
    audio = signal(10, [(1.0, 3.0), (3.4, 5.0), (6.5, 8.0)])
    close(listen.utterances(audio), [(1.0, 5.0), (6.5, 8.0)])


def test_a_long_utterance_is_cut_at_its_quietest_moment():
    audio = signal(50, [(1.0, 21.0), (21.3, 45.0)])  # a short dip, not a pause
    spans = listen.utterances(audio)
    assert len(spans) == 2
    assert all(b - a <= listen.MAX_PIECE_S for a, b in spans)
    assert 21.0 <= spans[0][1] <= 21.3


def test_verse_class_windows_cover_the_opening_up_to_the_oblations_and_the_end():
    segs = [
        Segment(100.0, 104.0, "First canto, chapter nine, text one"),
        Segment(1300.0, 1310.0, "om ajnana timirandhasya"),
        Segment(3590.0, 3595.0, "thank you"),
    ]
    opening, end = listen.windows(segs, 3600.0, announce_at=100.0, has_verse=True)
    assert opening[0] <= 10.0 and opening[1] >= 1300.0 + 150
    assert opening[1] < 2000.0
    assert end == (3600.0 - listen.END_S, 3600.0)


def test_unannounced_verse_class_listens_from_the_start():
    (opening, _) = listen.windows([], 3600.0, announce_at=None, has_verse=True)
    assert opening[0] == 0.0 and opening[1] >= 900.0


def test_a_recording_without_a_verse_listens_to_its_first_and_last_minutes():
    assert listen.windows([], 3600.0, announce_at=None, has_verse=False) == [
        (0.0, listen.NO_VERSE_S),
        (3600.0 - listen.END_S, 3600.0),
    ]


def test_short_recording_has_one_window():
    assert listen.windows([], 200.0, announce_at=10.0, has_verse=True) == [(0.0, 200.0)]


def test_pieces_get_absolute_word_times():
    audio = signal(120, [(102.0, 104.0), (106.0, 107.0)])
    asked = []

    def hear(index, start, end):
        asked.append((start, end))
        return {"segments": [{"text": " hello there", "start": 0.2, "end": 1.2, "words": [
            {"word": " hello", "start": 0.2, "end": 0.6},
            {"word": " there", "start": 0.7, "end": 1.2},
        ]}]}  # fmt: skip

    heard = listen.transcribe_pieces(audio, (100.0, 120.0), hear)
    assert heard.window == (100.0, 120.0)
    assert [round(p.start, 1) for p in heard.pieces] == [102.0, 106.0]
    assert abs(heard.pieces[0].words[0].start - (asked[0][0] + 0.2)) < 0.001
    assert heard.pieces[0].text == "hello there"


def test_a_piece_without_word_times_spreads_the_words():
    audio = signal(8, [(2.0, 4.0)])

    def hear(index, start, end):
        return {"segments": [{"text": "one two", "start": 0.0, "end": 2.0}]}

    piece = listen.transcribe_pieces(audio, (0.0, 8.0), hear).pieces[0]
    assert [w.text for w in piece.words] == ["one", "two"]
    assert piece.words[0].start >= piece.start - 0.2 and piece.words[1].end <= piece.end + 0.3


def test_heard_survives_a_round_trip_through_json():
    heard = listen.Heard((1.0, 9.0), [listen.Piece(2.0, 3.0, [listen.Word(2.1, 2.4, "om")])])
    assert listen.Heard.from_dict(heard.to_dict()) == heard


def test_a_long_utterance_is_split_at_its_short_pauses():
    # four phrases 0.5 s apart: one utterance of 17 s, too long for Whisper to hear all of it
    phrases = [(1.0, 5.0), (5.5, 9.5), (10.0, 14.0), (14.5, 18.0)]
    audio = signal(30, [*phrases, (21.0, 24.0), (24.5, 27.0)])
    close(listen.utterances(audio), [*phrases, (21.0, 27.0)])
