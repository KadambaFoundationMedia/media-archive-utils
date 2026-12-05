"""Words Whisper was not sure of are written as [unclear], never as its guess."""

from mam.config import Settings
from mam.helpers.transcriber import Segment, Transcript, srt_text
from mam.helpers.transcriber.unclear import (
    join_pieces,
    marked_text,
    marked_transcript,
    words_from_tokens,
)


def seg(text: str, *certainty: float, start: float = 0.0, **kw) -> Segment:
    words = [{"w": w, "p": p} for w, p in zip(text.split(), certainty, strict=True)]
    return Segment(start, start + 2.0, text, "en", words=words, **kw)


def test_a_guessed_word_becomes_unclear_and_keeps_its_punctuation():
    s = seg("I do swimming diplomas and shadows.", 0.10, 0.35, 0.74, 0.83, 0.59, 0.24)
    assert marked_text(s, 0.3) == "[unclear] do swimming diplomas and [unclear]."


def test_one_word_between_two_guesses_and_one_left_at_the_end_go_with_them():
    s = seg("I'm just like shut up.", 0.22, 0.25, 0.90, 0.09, 0.98)
    assert marked_text(s, 0.3) == "[unclear]."  # 'like' sits between guesses, 'up' trails one


def test_the_first_word_of_a_longer_line_needs_to_be_much_less_certain():
    s = seg("Therefore we talk about death", 0.27, 0.9, 0.9, 0.9, 0.9)
    assert marked_text(s, 0.4) == "Therefore we talk about death"
    s = seg("Goldriss we talk about death", 0.15, 0.9, 0.9, 0.9, 0.9)
    assert marked_text(s, 0.4) == "[unclear] we talk about death"
    assert marked_text(seg("Shut up.", 0.34, 0.99), 0.4) == "[unclear]."  # a short line: no leeway


def test_a_clear_line_is_left_exactly_as_it_was():
    s = Segment(0, 2, "Hare Krishna,  we are reading", words=[{"w": "Hare", "p": 0.9}])
    assert marked_text(s, 0.3) == "Hare Krishna,  we are reading"


def test_off_or_without_certainty_the_text_stays():
    s = seg("shut up", 0.1, 0.1)
    assert marked_text(s, 0) == "shut up"
    assert marked_text(Segment(0, 1, "old transcript"), 0.3) == "old transcript"
    timed = Segment(0, 1, "timed only", words=[{"w": "timed", "s": 0.0, "e": 0.5}])
    assert marked_text(timed, 0.3) == "timed only"


def test_pieces_of_one_word_are_not_split_apart():
    words = [{"w": "self", "p": 0.9}, {"w": "-esteem", "p": 0.9, "glue": True}]
    assert join_pieces([w["w"] for w in words], words) == "self-esteem"


def test_the_rebuilt_line_gets_the_glossary_spelling():
    from mam.helpers.transcriber import glossary

    terms = glossary.build([{"source": "Kṛṣṇa", "variants": ["Krishna"]}])
    s = seg("Krishna said blah", 0.9, 0.9, 0.1)
    assert marked_text(s, 0.3, terms) == "Kṛṣṇa said [unclear]"


class FakeTokenizer:
    eot = 100
    VOCAB = {1: " shut", 2: " up", 3: ".", 4: " self", 5: "-esteem"}

    def split_to_word_tokens(self, tokens):
        words, groups = [], []
        for t in tokens:
            if t >= self.eot:
                words.append("")
                groups.append([t])
                continue
            piece = self.VOCAB[t]
            if words and piece == ".":
                words.append(piece)
                groups.append([t])
            else:
                words.append(piece)
                groups.append([t])
        return words, groups


def test_token_certainty_becomes_word_certainty():
    # 150 is a timestamp token: it has no word. The full stop does not count against its word.
    got = words_from_tokens(
        FakeTokenizer(),
        [150, 1, 2, 3, 4, 5, 160],
        [0.0, 0.1, 0.9, 0.2, 0.8, 0.6, 0.0],
    )
    assert got == [
        {"w": "shut", "p": 0.1},
        {"w": "up.", "p": 0.9},
        {"w": "self-esteem", "p": 0.7},
    ]


def test_the_transcript_file_shows_unclear_and_the_stored_text_stays():
    t = Transcript([seg("shut up", 0.1, 0.2)], "en", "mlx-whisper", None, "m", None, "mlx")
    settings = Settings(transcribe_unclear_below=0.3, transcribe_glossary_fix=False)
    shown = marked_transcript(t, settings)
    assert "[unclear]" in srt_text(shown) and "shut" not in srt_text(shown)
    assert t.segments[0].text == "shut up"  # the tools still match on what was decoded


def test_mlx_segments_keep_the_certainty():
    from mam.helpers.transcriber.backends import _mlx_segments

    raw = {
        "segments": [
            {"start": 1.0, "end": 2.0, "text": "shut up",
             "certainty": [{"w": "shut", "p": 0.1}, {"w": "up", "p": 0.9}]}
        ]
    }  # fmt: skip
    assert _mlx_segments(raw, False)[0].words == [{"w": "shut", "p": 0.1}, {"w": "up", "p": 0.9}]
    timed = {
        "segments": [
            {"start": 1.0, "end": 2.0, "text": "up",
             "words": [{"word": " up", "start": 1.0, "end": 2.0, "probability": 0.5}]}
        ]
    }  # fmt: skip
    assert _mlx_segments(timed, True)[0].words == [{"w": "up", "s": 1.0, "e": 2.0, "p": 0.5}]


def test_whispercpp_tokens_become_word_certainty():
    from mam.helpers.transcriber.backends import cpp_segments

    data = {
        "transcription": [
            {
                "text": " Shut up.",
                "offsets": {"from": 0, "to": 900},
                "tokens": [
                    {"text": "[_BEG_]", "p": 0.99},
                    {"text": " Sh", "p": 0.2},
                    {"text": "ut", "p": 0.4},
                    {"text": " up", "p": 0.9},
                    {"text": ".", "p": 0.1},
                    {"text": "[_TT_45]", "p": 0.1},
                ],
            }
        ]
    }
    words = cpp_segments(data)[0][0].words
    assert words == [{"w": "Shut", "p": 0.3}, {"w": "up.", "p": 0.9}]


def test_the_trimmed_transcript_keeps_the_certainty_without_old_times():
    from mam.tools.class_trimmer.sections import remap_segments

    s = Segment(10, 12, "shut up", words=[{"w": "shut", "p": 0.1, "s": 10.0, "e": 11.0}])
    moved = remap_segments([s], [(5.0, 20.0)])[0]
    assert moved.start == 5.0 and moved.words == [{"w": "shut", "p": 0.1}]
    plain = Segment(10, 12, "x", words=[{"w": "x", "s": 10.0, "e": 11.0}])
    assert remap_segments([plain], [(5.0, 20.0)])[0].words is None


def test_a_cached_transcript_without_certainty_is_made_again(tmp_path, monkeypatch):
    from mam.helpers.local_db.db import session_scope
    from mam.helpers.transcriber import store

    made = []

    def fake(audio, settings, language):
        made.append(1)
        words = [{"w": "x", "p": 0.9}] if settings.transcribe_unclear_below else None
        return Transcript(
            [Segment(0, 1, "x", "en", words=words)], "en", "mlx-whisper", None, "m", None, "mlx"
        )

    monkeypatch.setattr(store, "run_backend", fake)
    off = Settings(transcribe_unclear_below=0)
    on = Settings(transcribe_unclear_below=0.3)
    audio = tmp_path / "a.mp3"
    with session_scope() as session:
        store.transcribe(session, audio, "abc", off)
        assert store.transcribe(session, audio, "abc", off)[1]  # cached
        assert not store.transcribe(session, audio, "abc", on)[1]  # made again
        assert store.transcribe(session, audio, "abc", on)[1]
        assert store.transcribe(session, audio, "abc", off)[1]
    assert len(made) == 2
