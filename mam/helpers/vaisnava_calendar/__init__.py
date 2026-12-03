"""Vaisnava calendar: which festivals and events fall on a recording's date.

Reads an iCalendar export (docs/references/vaisnava-calendar-amsterdam-export.ics, see
helpers/vaisnava-calendar/SPECS.md). Evidence only: the Renamer uses it to confirm a date and to
suggest a WHAT and category for a recording that has none; it never overrides anything.
"""

from mam.helpers.vaisnava_calendar.calendar import Event, VaisnavaCalendar, load_calendar

__all__ = ["Event", "VaisnavaCalendar", "load_calendar"]
