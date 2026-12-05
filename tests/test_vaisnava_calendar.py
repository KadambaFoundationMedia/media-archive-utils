from datetime import date

from mam.helpers.vaisnava_calendar.calendar import VaisnavaCalendar, load_calendar, parse_ics
from mam.tools.renamer.resolve import Resolver

ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;VALUE=DATE:20150905
SUMMARY:Sri Krsna Janmastami: Appearance of Lord Sri Krsna
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20150905
SUMMARY:Break fast 05:33 - 11:01 (DST)
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20150906
SUMMARY:(Fast today)
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20150921
SUMMARY:Radhastami: Appearance of Srimati Radharani\\, daughter of Vrsabhanu
END:VEVENT
END:VCALENDAR
"""


def test_parse_skips_noise_and_unescapes():
    events = parse_ics(ICS)
    assert [e.name for e in events] == [
        "Sri Krsna Janmastami: Appearance of Lord Sri Krsna",
        "Radhastami: Appearance of Srimati Radharani, daughter of Vrsabhanu",
    ]


def test_lookup_and_coverage():
    cal = VaisnavaCalendar(parse_ics(ICS))
    assert cal.events_on(date(2015, 9, 5))[0].name.startswith("Sri Krsna Janmastami")
    assert cal.events_on(date(2015, 9, 7)) == []
    assert cal.covers(date(2015, 9, 10)) and not cal.covers(date(2009, 1, 1))


def test_real_export_loads(settings):
    cal = load_calendar(settings.vaisnava_calendar_path)
    assert len(cal) > 1000
    assert any("Janmastami" in e.name for e in cal.events_on(date(2015, 9, 5)))


def _resolver(reference, settings):
    cal = VaisnavaCalendar(parse_ics(ICS))
    return Resolver(reference, [p for _, p in settings.import_roots], calendar=cal)


def test_festival_gives_what_and_category_when_none(reference, settings):
    path = settings.media_sample_files_path / "cal" / "2015-09-05_KKS.mp3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    p = _resolver(reference, settings).propose(path)
    assert p.what == "Janmastami" and p.category == "Janmastami"
    assert "Vaisnava calendar" in " ".join(p.notes)
    assert p.new_name.startswith("2015-09-05_KKS_Janmastami")


def test_festival_never_overrides_a_what(reference, settings):
    path = settings.media_sample_files_path / "cal" / "2015-09-05_KKS_SB-3-6-6.mp3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    p = _resolver(reference, settings).propose(path)
    assert p.what == "SB-3-6-6" and p.category != "Janmastami"


def test_no_festival_leaves_name_alone(reference, settings):
    path = settings.media_sample_files_path / "cal" / "2015-09-07_KKS.mp3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    assert _resolver(reference, settings).propose(path).what is None


def test_festival_confirms_an_ambiguous_date(reference, settings):
    path = settings.media_sample_files_path / "cal2" / "Janmastami 09-05-15.mp3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    p = _resolver(reference, settings).propose(path)
    assert p.flags == []
    assert p.when == "2015-09-05"


def test_generic_category_on_many_days_is_no_festival(reference, settings):
    from mam.helpers.vaisnava_calendar.calendar import Event

    events = [Event(date(2015, 1 + i % 12, 1 + i // 12), "Sri X -- Appearance") for i in range(60)]
    resolver = Resolver(
        reference, [p for _, p in settings.import_roots], calendar=VaisnavaCalendar(events)
    )
    assert resolver._festival_categories(date(2015, 1, 1)) == []
