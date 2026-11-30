"""Section detection on the reviewed recordings, within 1.5 s per boundary.

The transcripts and audio are private and never committed. This test reads them from
`MAM_TRIM_TRANSCRIPTS` (default `~/.mam/scratch/trim-transcripts`) and is skipped without
them: `<sample>.json` is the transcript of the original recording, `<sample>.heard.json` the
short-piece listening of the class cut at the kirtan end. Only times are in golden.yaml.
"""

import json
import os
from pathlib import Path

import pytest
import yaml

from mam.helpers.transcriber import Segment, Transcript
from mam.helpers.vedabase import parse_verse_page
from mam.tools.class_discoverer.announce import best_announcement, find_announcements
from mam.tools.class_trimmer.listen import Heard
from mam.tools.class_trimmer.sections import detect_sections
from tests.conftest import FIXTURES

TOLERANCE_S = 1.5
CASES = [
    c
    for c in yaml.safe_load((FIXTURES / "golden.yaml").read_text())["class_trimmer"]
    if c.get("sample")
]
PRIVATE = Path(
    os.environ.get("MAM_TRIM_TRANSCRIPTS", Path.home() / ".mam" / "scratch" / "trim-transcripts")
)


def detect(case):
    full = PRIVATE / f"{case['sample']}.json"
    heard = PRIVATE / f"{case['sample']}.heard.json"
    if not full.exists() or not heard.exists():
        pytest.skip("the private transcripts are not on this computer")
    listened = json.loads(heard.read_text())
    cut, duration = listened["cut"], listened["duration"]
    segments = [
        Segment(max(0.0, s["start"] - cut), s["end"] - cut, s["text"], words=s.get("words"))
        for s in json.loads(full.read_text())["segments"]
        if s["end"] > cut
    ]
    for s in segments:  # word times are on the original's timeline too
        s.words = [{**w, "s": w["s"] - cut, "e": w["e"] - cut} for w in s.words or []] or None
    verse = parse_verse_page((FIXTURES / "vedabase" / f"{case['verse']}.html").read_text())
    best, _ = best_announcement(
        find_announcements(Transcript(segments, "en", "", None, "", None, ""))
    )
    found = detect_sections(
        segments,
        duration,
        verses=[verse],
        announce_at=best.start if best else None,
        heard=[Heard.from_dict(h) for h in listened["heard"]],
    )
    return found, cut


@pytest.mark.parametrize("case", CASES, ids=[c["verse"] for c in CASES])
def test_reviewed_boundaries(case):
    found, cut = detect(case)
    got = {s.label: s for s in found.sections if s.label != "ambience"}
    wrong = []
    for want in case["sections"]:
        if want["label"] == "ambience":
            continue
        section = got.get(want["label"])
        if section is None:
            wrong.append(f"{want['label']}: not found")
            continue
        if abs(section.start + cut - want["start"]) > TOLERANCE_S:
            wrong.append(f"{want['label']} starts {section.start + cut - want['start']:+.1f} s")
        if want.get("check_end") and abs(section.end + cut - want["end"]) > TOLERANCE_S:
            wrong.append(f"{want['label']} ends {section.end + cut - want['end']:+.1f} s")
    if "closing" in case:
        after = got["class-and-questions"].end + cut - case["closing"]
        if not 0.0 <= after <= 10.0:
            wrong.append(f"the class ends {after:+.1f} s from the start of the closing words")
    assert not wrong, "; ".join(wrong)
