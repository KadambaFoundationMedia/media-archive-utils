"""The places in a class where one section ends and the next begins (no side effects).

Rules decided 2026-11-30 on two classes with reviewed times (SPEC.md section 4, Class-trimmer).
Everything works on `Piece`s: stretches of speech with word times, from the short-piece listening
at the edges of the recording and from the transcript elsewhere.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

from mam.helpers.transcriber import Segment
from mam.helpers.vedabase import Verse
from mam.tools.class_discoverer.match import ngrams, normalize_words, skeleton
from mam.tools.class_discoverer.numbers import ORDINALS, parse_number, tokenize
from mam.tools.class_trimmer import phrases
from mam.tools.class_trimmer.listen import Heard, Piece, Word, spread_words

LINE_MATCH = 0.70  # similarity of consonants at which a line of the verse counts as heard
LAST_LINE_MATCH = 0.65
MIN_PASS_S = 8.0  # the first line cannot return sooner than this
BLIND_PASS_S = 20.0  # ... or than this when the last line was never recognised
WORD_MATCH = 0.70  # a Sanskrit word of the synonyms as Whisper spells it
SEARCH_S = 30 * 60.0
ANNOUNCE_BEFORE_S, ANNOUNCE_AFTER_S = 30.0, 180.0
UNANNOUNCED_S = 15 * 60.0
NUMBERS_BEFORE_S = 20.0  # 'Okay, six, five' this soon before the chanting
NUMBERS_WORDS = 10  # ... in a piece this short
OBLATION_PAUSE_S = 2.0
OBLATION_LOOKBACK_S = 30.0
MAHA_WITHIN_S = 8 * 60.0
MAHA_GAP_S = 20.0
MAHA_AFTER_S = 5 * 60.0
PRAYER_SPAN_S = 120.0  # a second prayer line this soon confirms the first
PRAYER_GAP_S = 20.0
END_S = 150.0
SPEECH_P = 0.5  # a second holds speech from this voice-model probability on
SPEECH_SHARE = 0.3  # a line is real when this share of its seconds holds speech
CLASS_WITHIN_S = 20.0  # the class is spoken again this soon after the last prayer
SAME_WORD_S = 3.0

_BOOK_WORD = re.compile(
    r"bhagavatam|bhagavadgita|bhagavad|gita|cantos?|kant[a-z]*|kanchu|chapter|reading|"
    r"c[h]?aritamrta|charitamrita|lila"
)
_THANKS = re.compile(r"\bthank you very much\b")
# words that alone are not the class: fillers, and the calls and names of the prayers
_FILLER = {
    "yeah", "yes", "okay", "ok", "thank", "you", "very", "much", "amen", "uh", "um", "hm",
    "oh", "alright", "all", "right", "wow", "bye", "so",
}  # fmt: skip
_KI_JAYA = re.compile(r"\bki\s+ja[a-z]*\b|\bkij[a-z]*\b|\b(?:maharaja?|prabhupada)\s+ki\b")
_MAHA = {"hare", "hari"}
_MAHA_NAMES = {"hare", "hari", "hale", "krishna", "krsna", "rama", "lama"}
# The prayers before the class (public Sanskrit mantras), as consonants for loose matching.
_PRAYERS = [
    skeleton(line)
    for line in (
        "om ajnana timirandhasya", "jnananjana salakaya", "caksur unmilitam yena",
        "tasmai sri gurave namah", "sri caitanya mano bhistam", "sthapitam yena bhutale",
        "he krsna karuna sindho", "vancha kalpa tarubhyas ca",
    )
]  # fmt: skip
_VERSE_WORD = {"text", "texts", "verse", "verses"}
_STOPWORDS = {"the", "of", "and", "to", "is", "a", "in", "that", "you", "he", "it", "who", "my"}
_DULL = {"this", "that", "with", "unto", "from", "they", "them", "have", "were", "which", "one"}


@dataclass
class Voice:
    """The voice model's probability that someone speaks, per second from `start` on (the end
    of the recording). Whisper writes words over applause, noise and silence; the voice model
    hears no speech there. Singing and applause are not speech."""

    start: float
    probs: list[float]

    def speech_end(self, a: float, b: float) -> float | None:
        """Where the speech of a line from `a` to `b` ends; None when hardly any of it is
        speech (a made-up line, also one running past the end of the recording). What lies
        before the measured part counts as speech."""
        if b <= self.start:
            return b
        if a < self.start:
            later = self.speech_end(self.start, b)
            return self.start if later is None else later
        b = min(b, self.start + len(self.probs))
        if b <= a:
            return None
        first, last = int(a - self.start), math.ceil(b - self.start)
        heard = [i for i in range(first, last) if self.probs[i] >= SPEECH_P]
        if len(heard) < SPEECH_SHARE * (last - first):
            return None
        return min(b, self.start + heard[-1] + 1)


@dataclass
class Text:
    """Pieces in time order and their words in one list."""

    pieces: list[Piece]

    def __post_init__(self) -> None:
        self.words: list[Word] = [w for p in self.pieces for w in p.words]
        self.piece_of: list[int] = [i for i, p in enumerate(self.pieces) for _ in p.words]

    def index_at(self, t: float) -> int:
        return next((i for i, w in enumerate(self.words) if w.start >= t), len(self.words))

    def piece_at(self, t: float) -> int:
        """Index of the piece that is being said at `t` (the last one that started)."""
        found = 0
        for i, p in enumerate(self.pieces):
            if p.start > t + 0.2:
                break
            if t < p.end:
                return i
            found = i
        return found

    def section_start(self, i: int) -> float:
        """When a section that starts with word `i` begins: with its piece (the audio) when the
        word opens it, as Whisper often places a first word late."""
        piece = self.pieces[self.piece_of[i]]
        if i == 0 or self.piece_of[i - 1] != self.piece_of[i]:
            return min(piece.start, self.words[i].start)
        return self.words[i].start

    def piece_start(self, t: float, not_before: float, reach: float = 3.0) -> float:
        """The start of the piece being said at `t` when that is close (the first words of a
        piece are often garbled), else `t`."""
        start = self.pieces[self.piece_at(t)].start
        return start if not_before <= start <= t and t - start <= reach else t


def from_segments(segments: list[Segment]) -> list[Piece]:
    out = []
    for s in segments:
        words = [
            Word(float(w["s"]), float(w["e"]), str(w["w"]))
            for w in (s.words or [])
            if w.get("s") is not None and w.get("e") is not None
        ]
        out.append(Piece(s.start, s.end, words or spread_words(s.text.strip(), s.start, s.end)))
    return [p for p in out if p.words]


def timeline(segments: list[Segment], heard: list[Heard] | None) -> Text:
    """The listened pieces where there are any, the transcript everywhere else."""
    pieces = from_segments(segments)
    if heard:
        covered = [h.window for h in heard if any(p.words for p in h.pieces)]
        pieces = [p for p in pieces if not any(a <= (p.start + p.end) / 2 < b for a, b in covered)]
        pieces += [p for h in heard for p in h.pieces if p.words]
    return Text(sorted(pieces, key=lambda p: (p.start, p.end)))


def letters(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[^a-z]", "", text)


def similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


# ------------------------------------------------------------------ the verse
def lines_of(verse: Verse) -> list[str]:
    return [s for s in (skeleton(line) for line in verse.transliteration.split("\n")) if len(s) > 3]


def line_hits(text: Text, target: str, lo: float, hi: float, threshold: float) -> list[int]:
    """Word indices where `target` (consonants of a verse line) starts being heard."""
    skels = [skeleton(w.text) for w in text.words]
    found: list[tuple[float, int, int]] = []
    for i, w in enumerate(text.words):
        if not lo <= w.start < hi or not skels[i]:
            continue
        buffer, j, best, last = "", i, 0.0, i
        while j < len(skels) and len(buffer) < len(target) + 2:
            buffer += skels[j]
            if len(buffer) >= len(target) - 2:
                score = similar(target, buffer)
                if score > best:
                    best, last = score, j
            j += 1
        if best >= threshold:
            found.append((best, i, last))
    taken: list[tuple[int, int]] = []
    for _, i, j in sorted(found, key=lambda f: (-f[0], f[1])):
        if all(j < a or i > b for a, b in taken):
            taken.append((i, j))
    return sorted(i for i, _ in taken)


@dataclass
class Chant:
    verse: Verse
    start: float  # when the speaker's chanting is first heard
    restart: float | None  # when the verse starts over
    heard: list[float]  # every time one of its lines is recognised


def _line_times(
    sources: list[Text], target: str, lo: float, hi: float, threshold: float
) -> list[float]:
    """When a line is heard, in any source; hearings within 3 s are one."""
    times = sorted(
        text.words[i].start for text in sources for i in line_hits(text, target, lo, hi, threshold)
    )
    merged: list[float] = []
    for t in times:
        if not merged or t - merged[-1] > SAME_WORD_S:
            merged.append(t)
    return merged


def find_chants(sources: list[Text], verses: list[Verse], lo: float, hi: float) -> list[Chant]:
    """The chanting of each verse heard after `lo`, the best candidate for the class verse
    first (one that is repeated, then the earliest). `sources[0]` is the timeline."""
    options: list[Chant] = []
    for verse in verses:
        lines = lines_of(verse)
        if not lines:
            continue
        starts = _line_times(sources, lines[0], lo, hi, LINE_MATCH)
        if not starts:
            continue
        first = starts[0]
        per_line = [starts] + [
            _line_times(sources, line, first, hi, LAST_LINE_MATCH) for line in lines[1:]
        ]
        lasts = [t for t in per_line[-1] if t > first] if len(lines) > 1 else []
        returns = []
        for t in starts[1:]:
            if lasts:
                if t - first >= MIN_PASS_S and any(first < x < t for x in lasts):
                    returns.append(t)
            elif t - first >= (BLIND_PASS_S if len(lines) > 1 else MIN_PASS_S):
                returns.append(t)
        every = sorted({t for line in per_line for t in line if t >= first})
        if lasts:
            half = sum(any(first - 1 <= t <= lasts[0] for t in line) for line in per_line)
            if half * 2 >= len(lines):
                after = _next_chanting(sources[0], lasts, every)
                if after is not None:
                    returns.append(after)
        options.append(Chant(verse, first, min(returns, default=None), every or [first]))
    return sorted(options, key=lambda c: (c.restart is None, c.start))


def _next_chanting(text: Text, lasts: list[float], every: list[float]) -> float | None:
    """The piece after the last line, when the chanting goes on there: the verse has started
    over even if Whisper garbled its first line."""
    done = text.pieces[text.piece_at(lasts[0])]
    for p in text.pieces:
        if p.start < done.end - 0.01:
            continue
        if any(p.start - 0.5 <= t < p.end for t in lasts):
            continue  # the last line once more
        if _is_english(p) or not any(t >= p.start + BLIND_PASS_S for t in every):
            return None
        return p.start
    return None


def _is_english(piece: Piece) -> bool:
    return len(_STOPWORDS & set(normalize_words(piece.text))) >= 2


# --------------------------------------------------------------- announcement
def _mentions_book(word: str) -> bool:
    return any(_BOOK_WORD.fullmatch(part) for part in normalize_words(word))


def _with_ordinal(words: list[Word], i: int) -> float:
    """'First canto', '3rd canto': the announcement starts at the ordinal."""
    if i and words[i].start - words[i - 1].start < 1.5:
        before = normalize_words(words[i - 1].text)
        if before and (before[-1] in ORDINALS or re.fullmatch(r"\d+(st|nd|rd|th)", before[-1])):
            return words[i - 1].start
    return words[i].start


def _verse_number_end(pieces: list[Piece], lo: float, hi: float) -> float | None:
    """When 'text 31' is complete, in one source of pieces."""
    words = [w for p in pieces for w in p.words if lo <= w.start < hi]
    for i, w in enumerate(words):
        if not set(normalize_words(w.text)) & _VERSE_WORD:
            continue
        for j in range(i + 1, min(len(words), i + 4)):
            tokens = tokenize(words[j].text)
            if tokens and parse_number(tokens, 0) is not None:
                return words[j].end
    return None


def announcement(
    segments: list[Segment], text: Text, hint: float | None
) -> tuple[float, float] | None:
    """(start, end) of the book and verse introduction. `hint` is the class discoverer's time,
    which may be early or missing."""
    lo = 0.0 if hint is None else max(0.0, hint - ANNOUNCE_BEFORE_S)
    hi = UNANNOUNCED_S if hint is None else hint + ANNOUNCE_AFTER_S
    sources = [from_segments(segments), text.pieces]
    starts = [
        _with_ordinal(words, i)
        for source in sources
        for words in [[w for p in source for w in p.words]]
        for i, w in enumerate(words)
        if lo <= w.start < hi and _mentions_book(w.text)
    ]
    if not starts:
        return None
    start = min(starts)
    ends = [e for s in sources if (e := _verse_number_end(s, start - 0.5, start + 60)) is not None]
    if ends:
        end = min(ends)
        # the introduction ends at the speaker's next pause
        pauses = [p.end for p in text.pieces if p.start <= end <= p.end + 0.3 and p.end - end < 4]
        return start, max([end, *pauses])
    end = start
    for p in text.pieces:
        if p.end <= start:
            continue
        talk = p.start - end > 2.0 or not phrases.mentions_verse_numbers(p.text)
        if talk and p.start > start:
            break
        end = max(end, p.end)
    return start, end


def chant_without_book(
    sources: list[Text], verses: list[Verse], hint: float | None
) -> float | None:
    """When the verse is first chanted, for a speaker who names no book before it. At least two
    hearings of its lines, so that a stray look-alike is not taken for the verse."""
    lo = 0.0 if hint is None else max(0.0, hint - ANNOUNCE_BEFORE_S)
    hi = UNANNOUNCED_S if hint is None else hint + ANNOUNCE_AFTER_S
    starts = [c.start for c in find_chants(sources, verses, lo, hi) if len(c.heard) >= 2]
    return min(starts, default=None)


def spoken_numbers(text: Text, chant_start: float) -> tuple[float, float] | None:
    """(start, end) of the verse numbers said just before the chanting ('Okay, six, five')."""
    for p in reversed(text.pieces):
        if p.start >= chant_start - 0.5 or len(p.words) > NUMBERS_WORDS:
            continue
        if p.end < chant_start - NUMBERS_BEFORE_S:
            break
        tokens = tokenize(p.text)
        numbers = sum(parse_number(tokens, i) is not None for i in range(len(tokens)))
        if numbers >= 2 or (numbers and set(normalize_words(p.text)) & _VERSE_WORD):
            return p.start, min(p.end, chant_start)
    return None


def mantra(text: Text, before: float, reach: float) -> tuple[float, float] | None:
    """(start, end) of the opening mantra before `before`."""
    found = [
        p
        for p in text.pieces
        if before - reach <= p.start < before and phrases.is_intro_mantra(p.text)
    ]
    if not found:
        return None
    return found[0].start, max(p.end for p in found)


def is_reading(text: Text, verses: list[Verse], lo: float, hi: float) -> bool:
    """Between the announcement and the verse the speaker reads something that belongs to the
    class (an earlier verse with its translation), not just talk while people find the page."""
    inside = [p for p in text.pieces if p.start >= lo - 0.5 and p.end <= hi + 0.5]
    words = [w for p in inside for w in normalize_words(p.text)]
    heard = ngrams(words)
    if any(len(heard & ngrams(normalize_words(v.translation))) >= 3 for v in verses):
        return True
    long = sum(
        len(p.words)
        for p in inside
        if len(p.words) >= 10 and len(_STOPWORDS & set(normalize_words(p.text))) >= 2
    )
    return long >= 25


# ------------------------------------------------ synonyms, translation, purport
def _says(sanskrit: str, heard: list[str], i: int) -> bool:
    """Word `i` is the Sanskrit word, alone or split in two by Whisper."""
    if similar(sanskrit, heard[i]) >= WORD_MATCH:
        return True
    if i + 1 >= len(heard):
        return False
    split = similar(sanskrit, heard[i] + heard[i + 1])
    # not when the next word is it by itself: then word `i` is something else
    return split >= WORD_MATCH and split > similar(sanskrit, heard[i + 1])


def find_synonyms(text: Text, verse: Verse, lo: float, hi: float) -> int | None:
    """Word index of the first Sanskrit word that is followed by its English meaning."""
    pairs = []
    for sanskrit, english in verse.synonyms:
        meaning = {w for w in normalize_words(english) if len(w) >= 4 and w not in _DULL}
        if len(letters(sanskrit)) >= 4 and meaning:
            pairs.append((letters(sanskrit), meaning))
    for group in (pairs[:4], pairs):
        i = _first_pair(text, group, lo, hi)
        if i is not None:
            return i
    return None


def _first_pair(text: Text, pairs: list, lo: float, hi: float) -> int | None:
    heard = [letters(w.text) for w in text.words]
    for i, w in enumerate(text.words):
        if not lo <= w.start < hi:
            continue
        for sanskrit, meaning in pairs:
            if not _says(sanskrit, heard, i):
                continue
            after = {x for v in text.words[i + 1 : i + 13] for x in normalize_words(v.text)}
            matched = meaning & after
            if not (len(matched) >= 2 or any(len(x) >= 5 for x in matched)):
                continue
            while i > 0 and text.words[i - 1].start >= lo:  # said twice, or repeated
                if similar(sanskrit, heard[i - 1]) < WORD_MATCH:
                    break
                i -= 1
            return i
    return None


def spoken(sources: list[Text], word: str, lo: float, hi: float) -> float | None:
    """When the speaker says a section's name ('translation', 'purport'). Either source may
    drop the word, so both the transcript and the second listening are searched."""
    times = sorted(
        w.start
        for text in sources
        for w in text.words
        if lo <= w.start < hi and normalize_words(w.text)[:1] in ([word], [f"{word}s"])
    )
    if not times:
        return None
    # the two sources hear the same word a little apart, and Whisper tends to stretch a word
    # back over the pause before it: the later time is the closer one
    return max(t for t in times if t - times[0] <= SAME_WORD_S)


def find_translation(sources: list[Text], verse: Verse, lo: float, hi: float) -> float | None:
    """When the English translation starts: the spoken word, else its text."""
    said = spoken(sources, "translation", lo, hi)
    if said is not None:
        return said
    text = sources[0]
    matched = _translation_words(text, verse, lo, hi)
    return text.words[matched[0]].start if matched else None


def _translation_words(text: Text, verse: Verse, lo: float, hi: float) -> list[int]:
    """Indices of the words that are part of a three-word run of the translation."""
    wanted = ngrams(normalize_words(verse.translation))
    flat = [
        (part, i)
        for i, w in enumerate(text.words)
        if lo <= w.start < hi
        for part in normalize_words(w.text)
    ]
    found: set[int] = set()
    for k in range(len(flat) - 2):
        if tuple(part for part, _ in flat[k : k + 3]) in wanted:
            found.update(i for _, i in flat[k : k + 3])
    return sorted(found)


def find_purport(sources: list[Text], verse: Verse, began: float) -> float | None:
    """When the purport starts, after the translation that starts at `began`."""
    text = sources[0]
    matched = _translation_words(text, verse, began, began + 240)
    last = None
    for i in matched:
        if last is not None and i - last > 15:
            break
        last = i
    limit = text.words[last].end + 60 if last is not None else began + 180
    said = spoken(sources, "purport", began + 1.0, limit)
    if said is not None:
        return said
    if last is None or last + 1 >= len(text.words):
        return None
    return text.words[last + 1].start


# ------------------------------------------------------------------ oblations
def _maha_mantra(piece: Piece) -> bool:
    return sum(bool(set(normalize_words(w.text)) & _MAHA) for w in piece.words) >= 2


def _prayer_pieces(text: Text, lo: float, hi: float) -> list[int]:
    """Pieces in which one of the prayers is recognised."""
    found = {
        i for i, p in enumerate(text.pieces) if lo <= p.start < hi and phrases.is_oblation(p.text)
    }
    for i, p in enumerate(text.pieces):
        # each piece on its own, and never English: its consonants can look like a prayer
        if lo <= p.start < hi and not _is_english(p):
            alone = Text([p])
            if any(line_hits(alone, line, lo, hi, LINE_MATCH) for line in _PRAYERS):
                found.add(i)
    return sorted(found)


def find_oblations(text: Text, lo: float) -> tuple[float, float] | None:
    """(start, end): from 'om ajnana' (or the pause just before it) to the last Hare Krishna."""
    pieces = text.pieces
    prayers = _prayer_pieces(text, lo, lo + SEARCH_S)
    at = next(
        (
            i
            for i in prayers
            if any(0 < pieces[j].start - pieces[i].start <= PRAYER_SPAN_S for j in prayers)
            or any(
                0 <= p.start - pieces[i].start <= MAHA_AFTER_S and _maha_mantra(p) for p in pieces
            )
        ),
        None,
    )
    if at is None:
        return None
    # back to the pause before the prayers; a short noise does not interrupt a pause
    solid = [i for i in range(at) if pieces[i].end - pieces[i].start >= 1.0] + [at]
    first = at
    for before, i in zip(reversed(solid[:-1]), reversed(solid[1:]), strict=True):
        if pieces[i].start < pieces[at].start - OBLATION_LOOKBACK_S or pieces[i].start <= lo:
            break
        if pieces[i].start - pieces[before].end >= OBLATION_PAUSE_S:
            first = i
            break
    start = pieces[first].start
    end = None
    last = at
    for i in range(at, len(pieces)):
        p = pieces[i]
        if p.start > start + MAHA_WITHIN_S or (end is not None and p.start - end > MAHA_GAP_S):
            break
        if _maha_mantra(p):
            end = max(w.end for w in p.words if set(normalize_words(w.text)) & _MAHA_NAMES)
            last = i
    if end is None:  # no maha-mantra: the stretch that still sounds like the prayers
        end = pieces[at].end
        for i in prayers:
            if 0 <= pieces[i].start - end <= PRAYER_GAP_S:
                end = pieces[i].end
        return start, end
    heard_until = pieces[last].end
    for p in pieces[last + 1 :]:  # the rest of the mantra, garbled or faint
        words, pause = normalize_words(p.text), p.start - heard_until
        garbled = pause <= 1.5 and len(set(words) & _MAHA_NAMES) >= 2
        faint = pause <= 2.0 and set(words) <= _MAHA_NAMES | {"you", "om"}
        if not (garbled or faint):
            break
        end = heard_until = p.end
    return start, end


def _is_talk(piece: Piece) -> bool:
    """A piece in which somebody says something: not a filler, a call, a prayer, or the words
    Whisper invents over a short noise."""
    length, words = piece.end - piece.start, normalize_words(piece.text)
    if length < 0.6 or len(words) > 6 * length or set(words) <= _FILLER | _MAHA_NAMES:
        return False
    if _maha_mantra(piece) or _KI_JAYA.search(" ".join(words)):
        return False
    if sum(w in _MAHA_NAMES for w in words) * 2 >= len(words):
        return False
    return _is_english(piece) or not phrases.is_oblation(piece.text)


def class_resumes(text: Text, after: float) -> float | None:
    """When the class is spoken again after the oblations that end at `after`."""
    for p in text.pieces:
        if p.start > after + CLASS_WITHIN_S:
            break
        if p.start >= after - 0.3 and _is_talk(p):
            return p.start
    return None


# --------------------------------------------------------------- between sections
def pause_before(text: Text, onset: float) -> tuple[float, float] | None:
    """(end of the sound before, start of the sound) around a section that starts at `onset`,
    when it starts with a new piece."""
    for i, p in enumerate(text.pieces):
        if p.start >= onset - 0.1:
            if i == 0 or p.start - onset > 0.6:
                return None
            return text.pieces[i - 1].end, p.start
    return None


# ------------------------------------------------------------------ the end
def closing(
    segments: list[Segment], text: Text, duration: float, voice: Voice | None = None
) -> float | None:
    """When the closing words end: the last "ki jaya" of the closing minutes, or a "thank you
    very much" there with no more talk after it. Earlier calls never count, nor do words the
    voice model hears no speech under."""
    ends = []
    for source in (from_segments(segments), text.pieces):
        for p in source:
            if p.start < duration - END_S or not _spoken(p, voice):
                continue
            words = " ".join(normalize_words(p.text))
            if is_closing_call(words) or (
                _THANKS.search(words) and not _talk_after(text, p.end, voice)
            ):
                ends.append(p.end)
    return max(ends, default=None)


def is_closing_call(words: str) -> bool:
    """ "... ki jaya" in normalised words."""
    return bool(_KI_JAYA.search(words))


def _spoken(piece: Piece, voice: Voice | None) -> bool:
    return voice is None or voice.speech_end(piece.start, piece.end) is not None


def _talk_after(text: Text, at: float, voice: Voice | None = None) -> bool:
    return any(
        p.start >= at and len(p.words) >= 8 and _is_english(p) and _spoken(p, voice)
        for p in text.pieces
    )


def last_talk(text: Text, voice: Voice) -> tuple[float, str] | None:
    """Where the last real speech ends, word by word (a call and the applause after it can be
    one piece), and the words of that last piece."""
    found: tuple[float, str] | None = None
    for p in text.pieces:
        spoken = [
            (end, w.text) for w in p.words if (end := voice.speech_end(w.start, w.end)) is not None
        ]
        if not spoken:
            continue
        end = max(e for e, _ in spoken)
        if found is None or end >= found[0]:
            found = end, " ".join(normalize_words(" ".join(t for _, t in spoken)))
    return found


# ------------------------------------------------------------------ no verse
def first_speech(text: Text) -> float | None:
    """The start of the first piece of talk: not the end of the singing, a lone 'thank you' or
    the words Whisper invents over a short noise."""
    for p in text.pieces:
        length, words = p.end - p.start, normalize_words(p.text)
        if length >= 1.0 and len(words) <= 6 * length and _is_english(p):
            return p.start
    return None
