# Vaisnava calendar helper

## Table of contents
- Goals
- Requirements
- Vaisnava Calendar


## Goals
This helper is responsible for matching the date of important vaisnava festivals and events to the date of the recording to enrich, and sometimes correct the title and, possibly, suggest the correct category of a class to the Renamer tool

## Requirements
- @docs/references/vaisnava-calendar-amsterdam-export.ics
- @tools/renamer/SPECS.md will use this helper to confirm dates

## Vaisnava Calendar
The vaisnava calender follows the moon calendar in Gaudiya Vaisnavism. It lists important days, festival and events that followers of the Hare Krishna movement celebrate. For example Janmastami, Gaura-purinama, Nrsimha-caturdasi, Radhastami, etc.

The vaisnava calendar can be used to match titles to events and festivals. Secondly it can be used to suggest the correct media category for a recording that might not have one.

## Sources
Unfortunaly finding good and reliable source for downloadable ics or vaisnava calendars is difficult. But here are some samples
- https://github.com/gopa810/gaurabda-calendar
- https://www.harekrsna.de/artikel/vaishnava-calendar.htm


## Decisions (2026-12-03)
- Code: `mam/helpers/vaisnava_calendar/` (`load_calendar(path)`, `VaisnavaCalendar.events_on(date)`, `covers(date)`). The file path is the setting `vaisnava_calendar_path`.
- The export covers 2010-02-03 to 2026-12-27 for Amsterdam. Fasting, break-fast and similar notes are ignored; every other all-day entry is an event.
- The Renamer uses it as evidence only: it suggests a WHAT and category for a recording with no WHAT, and confirms a date reading. It never overrides a WHAT or a specific category, and does not flag conflicts. Details in SPEC.md, Renamer.
- Event names are matched to categories through `category_terms_folder` (no category list in the code). A festival needs a category row there (Janmastami, Radhastami, Gaura-purnima, ...) to be used.
