"""Hear the Sanskrit: the chanted verse, prayers and mantras.

Whisper writes chanted Sanskrit badly, loops on it or skips it ('Sarasvatham atanusucham' four
times for half of SB 3.1.21; the opening prayers missing altogether). A second model made for
Sanskrit (mam/helpers/sanskrit_asr, decided 2026-12-05) listens to the whole recording, cut at
the speaker's pauses, and once more in short overlapping windows to the minutes after the verse
announcement. What it hears is never written itself. It is compared, consonant by consonant,
with known texts: the verse's lines on vedabase.io and the prayers in
docs/references/sanskrit-prayers.json. Where a line is heard, the transcript gets that line.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from mam.config import Settings
from mam.helpers.progress import check_cancelled, report
from mam.helpers.sanskrit_asr import Recognizer, Token, load_recognizer
from mam.helpers.transcriber import Segment, Transcript
from mam.helpers.vedabase import Verse
from mam.tools.class_discoverer.match import skeleton
from mam.tools.class_trimmer.listen import SR, decode, pieces_in

log = logging.getLogger(__name__)

# the verse is chanted, and repeated, right after the announcement
WINDOW_S = 200.0
WINDOW_LENGTH_S, WINDOW_STEP_S = 6.0, 2.0  # short overlapping windows hear more than pieces do
# only chanting this close to the announcement counts for the verse; without one, the opening
BEFORE_S, AFTER_S = 30.0, 300.0
UNANNOUNCED_S = 600.0

# A verse is confirmed by its chanting when this share of its lines (by length) is heard within
# CHANT_SPAN_S. Measured on eight classes against twelve verse pages (2026-12-05): the right
# verse scored 0.85 to 1.0 on six, 0.74 and 0.59 on the other two; no wrong verse above 0.71.
CHANT_CONFIRM = 0.80
CHANT_SPAN_S = 60.0
MIN_VERSE_SOUNDS = 20  # a verse shorter than this cannot be told by its chanting alone

MIN_SOUNDS = 7  # consonants; a shorter line matches by chance
LEAST_LIKENESS = 0.65  # nothing below this is looked at
PARTNER_LIKENESS = 0.70
PARTNER_REACH_S = 25.0
SURE_PARTNER = 0.80
ALONE_LIKENESS, ALONE_SOUNDS = 0.85, 14
SINGLE_LIKENESS, SINGLE_SOUNDS = 0.85, 9  # a mantra of one line has no partner
TAIL_S = 0.4  # a sound still rings after the time of its last letter
LOOP_COPIES = 3  # this many lines with the same text are Whisper looping
LOOP_REACH_S = 60.0

PRAYERS_FILE = "sanskrit-prayers.json"

_DEVANAGARI = "कखगघङचछजझञटठडढणतथदधनपफबभमयरलळवशषसह"
_LATIN = "k kh g gh n c ch j jh n t th d dh n t th d dh n p ph b bh m y r l l v s s s h"
_SOUNDS = dict(zip(_DEVANAGARI, _LATIN.split(), strict=True)) | {
    "ं": "m", "ँ": "n", "ः": "h", "ृ": "r", "ऋ": "r",
}  # fmt: skip


def romanize(text: str) -> str:
    """The consonants of Devanagari text in Latin letters (vowels are not compared, so every
    other Devanagari sign counts as 'a'). Latin text passes unchanged."""
    return "".join(_SOUNDS.get(c) or ("a" if "ऀ" <= c <= "ॿ" else c) for c in text)


def span(announced_at: float | None) -> tuple[float, float]:
    """(from, to) seconds where the announced verse is chanted."""
    if announced_at is None:
        return 0.0, UNANNOUNCED_S
    return announced_at - BEFORE_S, announced_at + AFTER_S


# ------------------------------------------------------------------- listening
@dataclass
class Stream:
    """The consonants heard in one stretch of audio, each with its time in the recording."""

    sounds: str
    times: list[float]

    @classmethod
    def of(cls, tokens: Iterable[Token], offset: float = 0.0) -> Stream:
        sounds: list[str] = []
        times: list[float] = []
        for at, text in tokens:
            for sound in skeleton(romanize(text)):
                if not sounds or sounds[-1] != sound:
                    sounds.append(sound)
                    times.append(offset + at)
        return cls("".join(sounds), times)


@dataclass
class Heard:
    whole: list[Stream]  # the whole recording, cut at the pauses
    verse: list[Stream]  # overlapping windows after the announcement
    start: float = 0.0  # where the announcement is (0 without one)

    def around(self, announced_at: float | None) -> list[Stream]:
        """What counts as evidence for a verse named at that time: only what is near it."""
        lo, hi = span(announced_at)
        return [s for s in self.everything() if s.times and lo <= s.times[0] <= hi]

    def everything(self) -> list[Stream]:
        return self.whole + self.verse


def _transcribe(
    samples, spans: list[tuple[float, float]], model: Recognizer, progress: tuple[float, float]
) -> list[tuple[float, list[Token]]]:
    out = []
    for i, (a, b) in enumerate(spans):
        if i % 20 == 0:
            check_cancelled()
            low, high = progress
            report("Listening for Sanskrit", low + (high - low) * i / max(len(spans), 1))
        clip = samples[int(a * SR) : int((b + 0.2) * SR)].astype("float32") / 32768
        out.append((a, model.tokens(clip)))
    return out


def _kept(path: Path, make) -> list[tuple[float, list[Token]]]:
    if path.exists():
        return [
            (a, [tuple(t) for t in tokens]) for a, tokens in json.loads(path.read_text("utf-8"))
        ]
    got = make()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
    return got


def hear(audio: Path, sha: str, start: float, settings: Settings) -> Heard:
    """Listen for Sanskrit in the whole recording and, closer, after `start`. Kept in the work
    folder by the audio's content, so a re-run listens once."""
    start = max(0.0, float(int(start)))
    folder = settings.work_dir / "class-discoverer" / "sanskrit"
    loaded: dict[str, object] = {}

    def ready() -> tuple:
        if not loaded:
            loaded["model"] = load_recognizer(settings)
            loaded["samples"] = decode(audio)
        return loaded["samples"], loaded["model"]

    def whole() -> list[tuple[float, list[Token]]]:
        samples, model = ready()
        spans = pieces_in(samples, (0.0, len(samples) / SR))
        return _transcribe(samples, spans, model, (0.92, 0.96))

    def windows() -> list[tuple[float, list[Token]]]:
        samples, model = ready()
        end = min(start + WINDOW_S, len(samples) / SR)
        spans = []
        at = start
        while at < end - 1:
            spans.append((at, min(at + WINDOW_LENGTH_S, end)))
            at += WINDOW_STEP_S
        return _transcribe(samples, spans, model, (0.96, 0.98))

    return Heard(
        [Stream.of(t, a) for a, t in _kept(folder / f"{sha}.json", whole)],
        [Stream.of(t, a) for a, t in _kept(folder / f"{sha}-{int(start)}.json", windows)],
        start,
    )


# -------------------------------------------------------------------- matching
def _best_end(wanted: str, sounds: str) -> tuple[int, int]:
    """(edits, end) of the stretch of `sounds` that needs the fewest edits to become `wanted`
    (Myers' bit-parallel edit distance: a whole class is compared with every known line)."""
    masks: dict[str, int] = {}
    for i, sound in enumerate(wanted):
        masks[sound] = masks.get(sound, 0) | 1 << i
    full, last = (1 << len(wanted)) - 1, 1 << (len(wanted) - 1)
    up, down, edits = full, 0, len(wanted)
    best, end = edits + 1, 0
    for j, sound in enumerate(sounds, 1):
        same = masks.get(sound, 0)
        across = (((same & up) + up) ^ up) | same
        more = down | ~(across | up) & full
        less = up & across
        if more & last:
            edits += 1
        elif less & last:
            edits -= 1
        more, less = more << 1 & full, less << 1 & full
        either = same | down
        up = less | ~(either | more) & full
        down = more & either
        if edits < best:
            best, end = edits, j
    return best, end


def find(wanted: str, sounds: str) -> tuple[float, int, int]:
    """(likeness, from, to) of the stretch of `sounds` that is most like `wanted`: one minus the
    edits needed, per sound wanted."""
    m = len(wanted)
    if not m or not sounds:
        return 0.0, 0, 0
    edits, end = _best_end(wanted, sounds)
    if edits >= m:
        return 0.0, 0, 0
    first = max(0, end - 2 * m)  # a stretch with fewer than m edits is shorter than this
    return 1 - edits / m, first + _begin(wanted, sounds[first:end]), end


def _begin(wanted: str, sounds: str) -> int:
    """Where the best stretch ending at the end of `sounds` begins."""
    m = len(wanted)
    cost = list(range(m + 1))
    began = [0] * (m + 1)
    for j, sound in enumerate(sounds, 1):
        row, start = [0] * (m + 1), [j] * (m + 1)
        for i in range(1, m + 1):
            swap = cost[i - 1] + (wanted[i - 1] != sound)
            extra, missing = cost[i] + 1, row[i - 1] + 1
            if swap <= extra and swap <= missing:
                row[i], start[i] = swap, began[i - 1] if i > 1 else j - 1
            elif extra <= missing:
                row[i], start[i] = extra, began[i]
            else:
                row[i], start[i] = missing, start[i - 1]
        cost, began = row, start
    return began[m]


@dataclass(frozen=True)
class Occurrence:
    start: float
    end: float
    likeness: float
    passage: str
    index: int  # the line's number within the passage
    text: str
    sounds: int


def occurrences(
    passage: str, lines: Sequence[str], streams: Sequence[Stream], least: float = LEAST_LIKENESS
) -> list[Occurrence]:
    """Every place where a line of the passage is heard at least this well."""
    out = []
    for index, line in enumerate(lines):
        wanted = skeleton(line)
        if len(wanted) < MIN_SOUNDS:
            continue
        for stream in streams:
            todo = [(0, len(stream.sounds))]
            while todo:
                a, b = todo.pop()
                part = stream.sounds[a:b]
                if len(part) < 0.7 * len(wanted):
                    continue
                likeness, i, j = find(wanted, part)
                if likeness < least or j <= i:
                    continue
                out.append(
                    Occurrence(
                        stream.times[a + i],
                        stream.times[a + j - 1] + TAIL_S,
                        likeness,
                        passage,
                        index,
                        line,
                        len(wanted),
                    )
                )
                todo += [(a, a + i), (a + j, b)]  # the line may be said again
    return out


def _enough(sounds: int) -> float:
    return 0.68 if sounds >= 12 else 0.75 if sounds >= 9 else 0.85


def believed(found: Sequence[Occurrence], lines_in: dict[str, int]) -> list[Occurrence]:
    """The occurrences sure enough to write: a line with another line of the same passage heard
    close by, a long line heard almost perfectly, or a one-line mantra heard well. Where several
    claim the same moment, the better one stays."""

    def sure(o: Occurrence) -> bool:
        if o.sounds >= ALONE_SOUNDS and o.likeness >= ALONE_LIKENESS:
            return True
        if lines_in[o.passage] == 1:
            return o.sounds >= SINGLE_SOUNDS and o.likeness >= SINGLE_LIKENESS
        if o.likeness < _enough(o.sounds):
            return False
        return any(
            p.passage == o.passage
            and p.index != o.index
            and p.likeness >= PARTNER_LIKENESS
            and abs(p.start - o.start) <= PARTNER_REACH_S
            and (p.index > o.index) == (p.start > o.start)  # said in the text's order
            and min(p.end, o.end) - max(p.start, o.start) < 0.5 * (o.end - o.start)
            and max(p.likeness, o.likeness) >= SURE_PARTNER
            for p in found
        )

    chosen: list[Occurrence] = []
    for o in sorted(filter(sure, found), key=lambda o: -o.likeness * o.sounds):
        if all(
            min(o.end, c.end) - max(o.start, c.start) <= 0.4 * min(o.end - o.start, c.end - c.start)
            for c in chosen
        ):
            chosen.append(o)
    return sorted(chosen, key=lambda o: o.start)


def verse_lines(verse: Verse) -> list[str]:
    return [line.strip() for line in verse.transliteration.splitlines() if line.strip()]


def chant_score(verse: Verse, streams: Sequence[Stream]) -> tuple[float, float | None]:
    """(share, seconds): how much of the verse is heard within one minute, each line weighed by
    its length, and when the first line of it is clearly heard there."""
    lines = verse_lines(verse)
    sizes = [len(skeleton(line)) for line in lines]
    if sum(sizes) < MIN_VERSE_SOUNDS:
        return 0.0, None
    found = occurrences("verse", lines, streams, least=0.45)
    best, at = 0.0, None
    for anchor in sorted({o.start for o in found}):
        near = [o for o in found if anchor - 5 <= o.start <= anchor + CHANT_SPAN_S]
        heard = [max((o.likeness for o in near if o.index == i), default=0.0) for i in
                 range(len(lines))]  # fmt: skip
        share = sum(h * size for h, size in zip(heard, sizes, strict=True)) / sum(sizes)
        if share > best:
            clear = [o.start for o in near if o.likeness >= LEAST_LIKENESS]
            best, at = share, min(clear, default=anchor)
    return best, at


def load_prayers(settings: Settings) -> dict[str, list[str]]:
    path = settings.sanskrit_glossary_path.with_name(PRAYERS_FILE)
    return {p["name"]: p["lines"] for p in json.loads(path.read_text(encoding="utf-8"))}


def passages_heard(
    heard: Heard, verses: Sequence[Verse], prayers: dict[str, list[str]]
) -> list[Occurrence]:
    """Where lines of the (confirmed) verses and of the known prayers are heard."""
    passages = dict(prayers)
    for n, verse in enumerate(verses):
        passages[f"verse {n}"] = verse_lines(verse)
    streams = heard.everything()
    found = [o for name, lines in passages.items() for o in occurrences(name, lines, streams)]
    return believed(found, {name: len(lines) for name, lines in passages.items()})


# --------------------------------------------------------------------- writing
def restore(transcript: Transcript, found: Sequence[Occurrence]) -> tuple[Transcript, int]:
    """The transcript with each recognised line written in its proper spelling, in place of what
    Whisper made of that moment. Returns it with the number of lines written."""
    if not found:
        return transcript, 0
    written = [Segment(round(o.start, 2), round(o.end, 2), o.text) for o in found]

    def covered(seg: Segment) -> float:
        return sum(max(0.0, min(seg.end, w.end) - max(seg.start, w.start)) for w in written)

    gone = [s for s in transcript.segments if covered(s) >= 0.5 * max(s.end - s.start, 0.001)]
    texts = Counter(s.text for s in transcript.segments)
    looped = {s.text for s in gone if texts[s.text] >= LOOP_COPIES} - {w.text for w in written}
    spans = [(min(s.start for s in gone if s.text == t), t) for t in looped]

    def rest_of_loop(seg: Segment) -> bool:
        """A copy of a looped line that stood where the Sanskrit now stands, running past it."""
        return any(seg.text == t and abs(seg.start - at) <= LOOP_REACH_S for at, t in spans)

    kept = [s for s in transcript.segments if s not in gone and not rest_of_loop(s)]
    for seg in kept:  # what Whisper timed into a recognised line gives way to it
        for w in written:
            if seg.start < w.start < seg.end and w.start - seg.start >= 0.5:
                seg.end = w.start
            elif w.start <= seg.start < w.end and seg.end - w.end >= 0.5:
                seg.start = w.end
    transcript.segments = sorted(kept + written, key=lambda s: (s.start, s.end))
    return transcript, len(written)
