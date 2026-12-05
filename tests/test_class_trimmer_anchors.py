"""The rules that place the section boundaries (decided 2026-11-30), on invented speech.

The "verse" is made up: no real transcript text belongs in this repository.
"""

from mam.helpers.transcriber import Segment
from mam.helpers.vedabase import Verse
from mam.tools.class_trimmer.listen import Heard, Piece, Word, spread_words
from mam.tools.class_trimmer.sections import detect_sections, validate

L1, L2 = "kalu vitara nopime dasu", "sudana rakoti valemi"
L3, L4 = "meghapa tirosu dhanim", "barola ketusan givata"
VERSE = Verse(
    transliteration="\n".join([L1, L2, L3, L4]),
    synonyms=[["kalu", "the bright lantern"], ["vitara", "spreading widely"]],
    translation=(
        "The bright lantern spreading widely in the morning gives light to everyone who "
        "lives near the quiet river and the green hills"
    ),
)
OTHER_L1 = "porudi gasena lubikam"
OTHER = Verse(
    transliteration="\n".join([OTHER_L1, "femaro tidu sakalen"]),
    synonyms=[["porudi", "the old bridge"]],
    translation="The old bridge carries every traveller safely across the water at night",
)
DURATION = 3000.0


def piece(start, end, text):
    return Piece(start, end, spread_words(text, start, end))


MANTRA = piece(10.0, 30.0, "Om namo bhagavate vasudevaya")
ANNOUNCE = piece(33.0, 40.0, "First canto, chapter nine, text thirty one")
CHATTER = piece(43.0, 46.0, "huh no ready")
FIRST_PASS = [
    piece(60.0, 66.0, L1),
    piece(67.0, 73.0, L2),
    piece(74.0, 80.0, L3),
    piece(81.0, 86.0, L4),
]
REPEATS = [
    piece(87.0, 93.0, L1),
    piece(94.0, 100.0, L2),
    piece(101.0, 107.0, L3),
    piece(150.0, 156.0, L4),
]
SYNONYMS = [
    piece(200.0, 204.0, "kalu the bright lantern"),
    piece(205.0, 210.0, "vitara spreading widely"),
]
TRANSLATION = [
    piece(220.0, 230.0, "Translation the bright lantern spreading widely in the morning gives"),
    piece(231.0, 237.0, "light to everyone who lives near the quiet river and the green hills"),
]
PURPORT = [
    piece(239.0, 265.0, "so here we see how the author explains this to a new student"),
    piece(266.0, 300.0, "and that is why we should listen carefully every single day"),
]
OBLATIONS = [
    piece(305.0, 327.0, "om ajnana timirandhasya jnananjana salakaya"),
    piece(328.0, 344.0, "sri krishna caitanya prabhu nityananda"),
    piece(344.5, 350.0, "Hare Krishna Hare Krishna Hare Rama Hare Rama Rama Rama Hare Hare"),
]
CLASS = [piece(356.0, 380.0, "now let us discuss what this means for us today")]
END = [
    piece(2890.0, 2895.0, "thank you for your time"),
    piece(2900.0, 2903.0, "Srila Prabhupada ki jaya"),
    piece(2904.0, 2907.0, "Maharaj ki jaya"),
]


def opening(**swap):
    parts = {
        "mantra": [MANTRA],
        "announce": [ANNOUNCE],
        "chatter": [CHATTER],
        "first": FIRST_PASS,
        "repeats": REPEATS,
        "synonyms": SYNONYMS,
        "translation": TRANSLATION,
        "purport": PURPORT,
        "oblations": OBLATIONS,
        "klass": CLASS,
        **swap,
    }
    return [p for group in parts.values() for p in group]


def run(pieces=None, end=END, announce_at=33.0, verses=(VERSE,), segments=None):
    pieces = opening() if pieces is None else pieces
    segments = (
        [Segment(p.start, p.end, p.text) for p in [*pieces, *end]] if segments is None else segments
    )
    heard = [Heard((0.0, 400.0), pieces), Heard((2850.0, DURATION), list(end))]
    det = detect_sections(
        segments, DURATION, verses=list(verses), announce_at=announce_at, heard=heard
    )
    assert not validate(det.sections, DURATION), det.sections
    return det, {s.label: s for s in det.sections}


def near(value, expected, tolerance=0.6):
    assert abs(value - expected) <= tolerance, (value, expected)


def test_every_boundary_of_a_full_class():
    det, by = run()
    assert [s.label for s in det.sections] == [
        "ambience", "intro-mantra", "book-verse-intro", "ambience", "sanskrit-verse-speaker",
        "sanskrit-verse-repeated", "synonyms", "ambience", "translation", "purport", "ambience",
        "oblations", "class-and-questions", "ambience",
    ]  # fmt: skip
    near(by["intro-mantra"].start, 10.0)
    near(by["book-verse-intro"].start, 33.0)  # where the announcement starts
    near(by["book-verse-intro"].end, 40.3)
    near(by["sanskrit-verse-speaker"].start, 60.0)
    near(by["sanskrit-verse-repeated"].start, 87.0)
    near(by["synonyms"].start, 200.0)
    near(by["translation"].start, 220.0)
    near(by["purport"].start, 239.0)
    near(by["oblations"].start, 305.0)
    near(by["oblations"].end, 355.0)  # about a second before the class is spoken again
    near(by["class-and-questions"].start, 355.0)
    near(by["class-and-questions"].end, 2908.0)  # one second after the last "ki jaya"
    assert det.sections[-1].end == DURATION and not det.sections[-1].keep
    assert det.sure, det.reasons


def test_speaker_verse_ends_when_the_first_line_returns_not_at_a_line_repeat():
    first = [
        piece(60.0, 66.0, L1),
        piece(66.2, 70.0, L2),
        piece(71.0, 73.0, L3),
        piece(73.5, 76.0, L3),  # the audience repeats line by line
        piece(77.0, 80.0, L4),
        piece(81.0, 84.0, L4),
    ]
    _, by = run(opening(first=first))
    near(by["sanskrit-verse-repeated"].start, 87.0)


def test_synonyms_start_at_the_first_sanskrit_word_with_its_meaning():
    lead = piece(190.0, 199.8, f"{L4} kalu kalu the bright lantern")
    _, by = run(opening(synonyms=[lead, SYNONYMS[1]]))
    near(by["synonyms"].start, [w for w in lead.words if w.text == "kalu"][0].start)


def test_spoken_purport_wins_over_the_translation_text():
    purport = [piece(238.0, 265.0, "Purport so here we see how the author explains this")]
    _, by = run(opening(purport=[*purport, PURPORT[1]]))
    near(by["purport"].start, 238.0)


def test_oblations_start_after_the_pause_even_when_the_first_words_are_garbled():
    garbled = piece(303.0, 304.6, "ah me some words nobody meant")
    _, by = run(opening(oblations=[garbled, *OBLATIONS]))
    near(by["oblations"].start, 303.0)


def test_a_class_that_follows_at_once_starts_after_the_last_hare_krishna():
    klass = [piece(350.6, 380.0, "now let us discuss what this means for us today")]
    _, by = run(opening(klass=klass))
    near(by["oblations"].end, 350.3)


def test_the_end_is_kept_without_ki_jaya():
    _, by = run(end=[piece(2990.0, 2996.0, "see you all tomorrow")])
    assert by["class-and-questions"].end == DURATION


def test_an_earlier_verse_read_once_is_kept():
    earlier = [
        piece(42.0, 50.0, OTHER_L1),
        piece(50.5, 56.0, "femaro tidu sakalen"),
        piece(
            56.5,
            59.0,
            "The old bridge carries every traveller safely across the water at night",
        ),
    ]
    det, by = run(opening(chatter=earlier), verses=(OTHER, VERSE))
    assert all(s.keep for s in det.sections if 31.0 < s.start < 80.0), det.sections
    near(by["sanskrit-verse-repeated"].start, 87.0)


def test_missing_synonyms_keep_everything_after_the_repeats_and_ask_for_a_look():
    det, by = run(opening(synonyms=[piece(200.0, 210.0, "so we go through the words now")]))
    near(by["sanskrit-verse-repeated"].end, 156.5, 1.0)
    assert by["synonyms"].keep
    assert not det.sure and any("synonyms" in r.lower() for r in det.reasons)


def test_one_chanting_and_no_synonyms_is_a_complete_class():
    det, by = run(opening(repeats=[], synonyms=[]))
    assert "sanskrit-verse-repeated" not in by
    near(by["translation"].start, 220.0)
    assert det.sure, det.reasons


def test_announcement_is_found_when_the_class_discoverer_has_none():
    det, by = run(announce_at=None)
    near(by["book-verse-intro"].start, 33.0)
    near(by["sanskrit-verse-repeated"].start, 87.0)
    assert det.sure, det.reasons  # announcement, chanting and translation were all heard


def test_a_class_start_that_is_too_early_still_finds_the_announcement():
    _, by = run(announce_at=0.0)
    near(by["book-verse-intro"].start, 33.0)
    near(by["book-verse-intro"].end, 40.3)


def test_without_a_verse_the_filler_before_the_talk_is_ambience():
    pieces = [
        piece(2.0, 3.0, "Thank you."),
        piece(12.0, 13.0, "Okay."),
        piece(
            20.0, 60.0, "welcome to the programme of the evening and to a story that you may like"
        ),
    ]
    det = detect_sections(
        [Segment(0.0, 60.0, "welcome to the programme"), Segment(60.0, 900.0, "more talk")],
        905.0,
        verses=None,
        announce_at=None,
        heard=[Heard((0.0, 240.0), pieces)],
    )
    assert [s.label for s in det.sections][:2] == ["ambience", "recording"]
    near(det.sections[0].end, 19.5)


def test_a_spoken_marker_that_the_second_listening_dropped_is_taken_from_the_transcript():
    purport = [piece(240.0, 265.0, "so here we see how the author explains this")]
    parts = opening(purport=[*purport, PURPORT[1]])
    segments = [Segment(p.start, p.end, p.text) for p in [*parts, *END]]
    segments.append(Segment(238.2, 239.2, "purport"))
    segments.sort(key=lambda x: x.start)
    _, by = run(parts, segments=segments)
    near(by["purport"].start, 238.2)


def test_the_later_of_two_times_for_the_same_marker_word_is_used():
    # the second listening stretches 'Translation' back over a pause; the transcript is closer
    words = [Word(217.0, 221.0, "Translation"), *TRANSLATION[0].words[1:]]
    parts = opening(translation=[Piece(217.0, 230.0, words), TRANSLATION[1]])
    segments = [Segment(p.start, p.end, p.text) for p in [*parts, *END] if p.start != 217.0]
    segments.append(Segment(219.8, 220.6, "Translation"))
    segments.sort(key=lambda x: x.start)
    _, by = run(parts, segments=segments)
    near(by["translation"].start, 219.8)


def test_talk_between_the_mantra_and_the_announcement_is_trimmed_as_ambience():
    parts = opening(
        announce=[
            piece(34.0, 35.0, "it's thirty one"),
            piece(38.0, 41.0, "First canto, chapter nine, text thirty one"),
        ],
        chatter=[],
    )
    det, by = run(parts, announce_at=38.0)
    near(by["intro-mantra"].end, 30.3)
    near(by["book-verse-intro"].start, 38.0)
    between = [
        s for s in det.sections if 30.5 < s.start < 37.0 or s.start == by["intro-mantra"].end
    ]
    assert between and all(s.label == "ambience" and not s.keep for s in between)


def test_the_ordinal_before_the_book_word_belongs_to_the_announcement():
    announce = piece(33.0, 40.0, "First canto, chapter nine, text thirty one")
    _, by = run(opening(announce=[announce]))
    near(by["book-verse-intro"].start, announce.words[0].start, 0.35)


def with_transcript(parts, *extra):
    segments = [Segment(p.start, p.end, p.text) for p in [*parts, *END]]
    return sorted([*segments, *extra], key=lambda x: x.start)


def test_a_returning_first_line_heard_only_by_the_transcript_counts():
    parts = opening(repeats=[piece(87.0, 93.0, "mmm hmm"), REPEATS[2], REPEATS[3],
                             piece(170.0, 176.0, L1)])  # fmt: skip
    segments = with_transcript(parts, Segment(87.2, 93.0, L1))
    _, by = run(parts, segments=segments)
    near(by["sanskrit-verse-repeated"].start, 87.2)


def test_a_garbled_return_after_the_last_line_still_ends_the_speaker_verse():
    parts = opening(repeats=[piece(87.0, 93.0, "something quite different"), *REPEATS[1:],
                             piece(170.0, 176.0, L1)])  # fmt: skip
    _, by = run(parts)
    near(by["sanskrit-verse-repeated"].start, 87.0)


def test_oblations_are_found_from_the_prayer_as_whisper_spells_it():
    prayer = [
        piece(305.0, 312.0, "om agyana timirand haasya"),
        piece(313.0, 318.0, "tasmai shri gurave nama"),
        piece(319.0, 326.0, "caitanya mano abhista stapitam yena butale"),
        piece(327.0, 344.0, "svayam rupa kada mahiam dadati"),
        OBLATIONS[2],
    ]
    _, by = run(opening(oblations=prayer))
    near(by["oblations"].start, 305.0)
    near(by["oblations"].end, 355.0)


def test_a_short_noise_does_not_hide_the_pause_before_the_oblations():
    noise = piece(301.6, 301.9, "this sentence is far too long for it")
    garbled = piece(303.0, 304.6, "ah me some words nobody meant")
    _, by = run(opening(oblations=[noise, garbled, *OBLATIONS]))
    near(by["oblations"].start, 303.0)


def test_a_garbled_end_of_the_maha_mantra_belongs_to_the_oblations():
    tail = piece(350.8, 355.0, "Hale Rama Hale Rama Rama Rama Hale Hale")
    _, by = run(opening(klass=[tail, piece(361.0, 380.0, "now let us discuss this")]))
    near(by["oblations"].end, 360.0)


def test_the_verse_whose_meaning_is_explained_is_the_class_verse():
    earlier = [
        piece(42.0, 46.0, OTHER_L1),
        piece(46.5, 50.0, "femaro tidu sakalen"),
        piece(
            50.5, 59.0, "The old bridge carries every traveller safely across the water at night"
        ),
        piece(59.2, 59.8, OTHER_L1),
    ]
    _, by = run(opening(chatter=earlier), verses=(OTHER, VERSE))
    near(by["sanskrit-verse-repeated"].start, 87.0)
    near(by["synonyms"].start, 200.0)


def test_a_long_chanting_without_a_recognised_repeat_asks_for_a_look():
    det, _ = run(opening(repeats=[piece(87.0, 150.0, "mmm hmm mmm hmm")]))
    assert not det.sure and any("repetition" in r.lower() for r in det.reasons)


def test_without_a_verse_noise_and_the_last_of_the_singing_are_not_speech():
    pieces = [
        piece(0.2, 6.4, "bhagavan ki jaya vaisnava vrinda ki jaya"),
        piece(15.0, 15.3, "this is a long sentence that nobody could say in so little"),
        piece(
            20.0, 60.0, "welcome to the programme of the evening and to a story that you may like"
        ),
    ]
    det = detect_sections(
        [Segment(0.0, 60.0, "welcome to the programme"), Segment(60.0, 900.0, "more talk")],
        905.0,
        verses=None,
        announce_at=None,
        heard=[Heard((0.0, 240.0), pieces)],
    )
    near(det.sections[0].end, 19.5)


def test_english_in_the_purport_is_not_taken_for_a_prayer():
    # consonants running from a short noise into English can look like a line of the prayers
    odd = [
        piece(255.0, 255.6, "stha pi"),
        piece(255.8, 262.0, "tam you know bhutale is what the story is about"),
    ]
    _, by = run(opening(purport=[PURPORT[0], *odd, PURPORT[1]]))
    near(by["oblations"].start, 305.0)


def test_synonyms_opening_a_piece_start_with_the_piece():
    # Whisper places the first word late: the piece (the audio) starts at 200
    words = [Word(201.6, 202.4, "kalu"), Word(202.5, 202.9, "the"), Word(203.0, 203.4, "bright"),
             Word(203.5, 204.0, "lantern")]  # fmt: skip
    _, by = run(opening(synonyms=[Piece(200.0, 204.0, words), SYNONYMS[1]]))
    near(by["synonyms"].start, 200.0, 0.35)


def test_calls_and_fillers_before_the_class_belong_to_the_oblations():
    between = [
        piece(351.5, 354.0, "Srila Prabhupada ki jaya"),
        piece(356.0, 356.8, "yeah"),
        piece(358.0, 359.0, "thank you"),
    ]
    talk = piece(364.0, 390.0, "now let us discuss what this means for us today")
    _, by = run(opening(klass=[*between, talk]))
    near(by["oblations"].end, 363.0)
    near(by["class-and-questions"].start, 363.0)


def test_without_a_clear_sentence_soon_after_the_oblations_nothing_more_is_trimmed():
    talk = piece(390.0, 420.0, "now let us discuss what this means for us today")
    _, by = run(opening(klass=[piece(356.0, 356.8, "yeah"), talk]))
    near(by["oblations"].end, 350.3)


def test_the_noise_whisper_turns_into_a_long_sentence_is_not_the_class():
    noise = piece(353.0, 353.4, "this is a long sentence that nobody could say in so little")
    talk = piece(360.0, 390.0, "now let us discuss what this means for us today")
    _, by = run(opening(klass=[noise, talk]))
    near(by["oblations"].end, 359.0)


def test_thank_you_very_much_closes_a_recording_without_a_heard_ki_jaya():
    end = [
        piece(2950.0, 2954.0, "thank you very much and see you"),
        piece(2956.0, 2957.0, "thank you"),
    ]
    _, by = run(end=end)
    near(by["class-and-questions"].end, 2955.0)


def test_thank_you_very_much_before_more_talk_is_not_the_end():
    end = [
        piece(2870.0, 2874.0, "thank you very much for that question"),
        piece(
            2880.0, 2900.0, "now the answer to it is in the second part of the story that we read"
        ),
    ]
    _, by = run(end=end)
    assert by["class-and-questions"].end == DURATION


def test_a_ki_jaya_before_the_closing_minutes_never_ends_the_class():
    early = piece(1500.0, 1503.0, "Srila Prabhupada ki jaya")
    parts = [*opening(), early]
    _, by = run(parts, end=[piece(2990.0, 2996.0, "see you all tomorrow")])
    assert by["class-and-questions"].end == DURATION


def gaps(det):
    return [(round(s.start, 1), round(s.end, 1)) for s in det.sections
            if s.label == "ambience" and 90 < s.start < 1000]  # fmt: skip


def test_a_long_gap_between_main_sections_is_trimmed_keeping_a_second():
    purport = [piece(247.0, 265.0, PURPORT[0].text), PURPORT[1]]
    det, by = run(opening(purport=purport))
    # translation ends at 237: half a second is kept on each side
    assert (237.5, 246.5) in gaps(det), gaps(det)
    near(by["purport"].start, 246.5)


def test_a_gap_of_two_seconds_between_sections_stays():
    det, _ = run()  # translation ends 237, purport starts 239
    assert not any(236.0 < a < 240.0 for a, _ in gaps(det)), gaps(det)


def test_a_pause_inside_a_section_is_left_alone():
    purport = [PURPORT[0], piece(280.0, 300.0, PURPORT[1].text)]  # 15 s within the purport
    det, _ = run(opening(purport=purport))
    assert not any(264.0 < a < 281.0 for a, _ in gaps(det)), gaps(det)


def test_a_short_wait_of_more_than_two_seconds_before_the_chanting_is_trimmed():
    chant = [piece(42.8, 49.0, L1), *FIRST_PASS[1:]]  # the announcement ends at 40
    det, by = run(opening(chatter=[], first=chant))
    assert any(s.label == "ambience" and 40.0 < s.start < 42.8 for s in det.sections)
    near(by["sanskrit-verse-speaker"].start, 42.5)


def test_a_marker_heard_in_the_plural_still_starts_its_section():
    cough = piece(237.8, 238.6, "yes")  # without the marker the purport would start here
    purport = piece(240.0, 265.0, "Purports so here we see how the author explains this")
    _, by = run(opening(purport=[cough, purport, PURPORT[1]]))
    near(by["purport"].start, 240.0)
