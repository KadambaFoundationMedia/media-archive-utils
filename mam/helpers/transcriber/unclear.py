"""Words Whisper was not sure of become [unclear].

Whisper has no way to say "I could not make this out": on muffled speech it writes the most
likely words, which are often invented. It does know how likely each word was, so both backends
store that certainty (0 to 1) with the words of a segment, and this module hides the guesses.

The stored segment text is never changed: the tools match verses and cuts on what was decoded.
Only what people and the language model read (the .srt file, the content discoverer's prompt)
shows [unclear].
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace

from mam.config import Settings
from mam.helpers.transcriber import glossary as glossaries
from mam.helpers.transcriber.chunking import collapse_loops, looks_looped
from mam.helpers.transcriber.models import Segment, Transcript

UNCLEAR = "[unclear]"
SHORT_LINE = 3  # words
_PUNCTUATION_AT_END = re.compile(r"[.,;:!?…]+$")


def _has_letters(text: str) -> bool:
    return any(c.isalnum() for c in text)


def group_words(pieces: Iterable[tuple[str, list[float]]]) -> list[dict]:
    """Decoded pieces as words with their certainty (the mean probability of their tokens).

    A piece with a leading space starts a word; one without ('-esteem') continues it.
    Punctuation joins the word before it and does not count towards its certainty."""
    words: list[tuple[str, list[float]]] = []
    for text, probabilities in pieces:
        piece = text.strip()
        if not piece:
            continue
        # U+FFFD: half a letter that whisper.cpp cut in two, part of a word, not punctuation
        punctuation = not any(c.isalnum() or c == "\ufffd" for c in piece)
        if words and (punctuation or not text.startswith(" ")):
            word, known = words[-1]
            words[-1] = (word + piece, known if punctuation else known + probabilities)
        else:
            words.append((piece, [] if punctuation else probabilities))
    return [
        {"w": word, "p": round(sum(known) / len(known), 3)} if known else {"w": word}
        for word, known in words
    ]


def words_from_tokens(tokenizer, tokens: list[int], probabilities: list[float]) -> list[dict]:
    """The words of a decoded segment from its tokens and their probabilities. Timestamp
    tokens are skipped."""
    kept = [(t, p) for t, p in zip(tokens, probabilities, strict=True) if t < tokenizer.eot]
    if not kept:
        return []
    texts, groups = tokenizer.split_to_word_tokens([t for t, _ in kept] + [tokenizer.eot])
    pieces: list[tuple[str, list[float]]] = []
    at = 0
    for text, group in zip(texts[:-1], groups[:-1], strict=True):
        pieces.append((text, [p for _, p in kept[at : at + len(group)]]))
        at += len(group)
    return group_words(pieces)


def guessed(words: list[dict], below: float) -> list[bool]:
    """Which words to hide: those under the certainty, one word between two of them (part of
    the same garble), and one word left at the end of a line after one ('shut up': once 'shut'
    is guessed, 'up' only follows from it).

    The first word of a longer line scores low even in clear speech (a sentence can start in
    many ways), so on its own it needs to be under half the certainty."""
    low = [w.get("p") is not None and w["p"] < below for w in words]
    if len(words) > SHORT_LINE and low[0] and not low[1] and words[0]["p"] >= below / 2:
        low[0] = False
    hide = list(low)
    for i in range(1, len(words) - 1):
        if low[i - 1] and low[i + 1]:
            hide[i] = True
    if len(words) > 1 and hide[-2]:
        hide[-1] = True
    return hide


def join_pieces(pieces: list[str], words: list[dict]) -> str:
    out = ""
    for piece, word in zip(pieces, words, strict=True):
        glue = word.get("glue") and not piece.startswith(UNCLEAR) and not out.endswith(UNCLEAR)
        out = f"{out}{piece}" if glue or not out else f"{out} {piece}"
    return out


def marked_text(segment: Segment, below: float, terms: glossaries.Glossary | None = None) -> str:
    """The segment's text with every run of guessed words written as one [unclear]. A segment
    with nothing to hide (or without certainty) keeps its stored text exactly."""
    words = segment.words or []
    if below <= 0 or not words:
        return segment.text
    hide = guessed(words, below)
    if not any(hide):
        return segment.text
    pieces: list[str] = []
    shown: list[dict] = []
    for i, word in enumerate(words):
        if not hide[i]:
            pieces.append(word["w"])
            shown.append(word)
        elif i + 1 == len(words) or not hide[i + 1]:  # the last word of the run speaks for it
            tail = _PUNCTUATION_AT_END.search(word["w"])
            pieces.append(UNCLEAR + (tail.group(0) if tail else ""))
            shown.append({})
    text = join_pieces(pieces, shown)
    if terms is not None:
        text, _ = terms.correct(text)
    return collapse_loops(text) if looks_looped(text) else text


def marked_transcript(transcript: Transcript, settings: Settings) -> Transcript:
    """A copy to read: the segments' text with [unclear] (the original stays as it is)."""
    below = settings.transcribe_unclear_below
    if below <= 0:
        return transcript
    terms = None
    if settings.transcribe_glossary_fix:
        terms = glossaries.load(settings.sanskrit_glossary_path)
    segments = [replace(s, text=marked_text(s, below, terms)) for s in transcript.segments]
    return replace(transcript, segments=segments)


def has_certainty(transcript: Transcript) -> bool:
    return any(w.get("p") is not None for s in transcript.segments for w in s.words or [])
