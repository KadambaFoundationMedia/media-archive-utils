# Renamer Tool

## Table of contents
- Goals
- Requirements
- Non standard filenames
- Examples of possible filenames
- Filename evidence and confidence
- mp3 tag information
- Travel schedule
- Parent (sub)folder evidence
- Filename convention (docs/references/filenaming-convention.md)
- Multiple languages

## Goals
The main goal is to rename files in the media archive according to our filenaming convention. The filename provides the first, and best, evidence of the date, type and location for that recording. When the filename does not provide all the required evidence, the parent folder name should be checked for any clues on a possible date, location and type. Next to check if the mp3 tag information inside mp3 files for any evidence. And last but not least, if evidence is still lacking the travel schedule table and media table in our baserow database could provide more insight. Files that have a high confidence should be renamed automatically. Files with low confidence should be flagged and added for review to the review portal. 

## Requirements
- Use local utilities for mp3 tag scanning
- Rename the file at their the original location (see "Move and postfix options" below for what happens to the original)
- Add a dry-run option
- Use @helpers/vaisnava-calendar/SPECS.md for matching dates to the vaisnava calendar

## Non standard filenames
The challenge is that many files do not follow any convention and in worst cases the date is missing or is not specific. We also have multiple date formats (US/EU/EN/NL) mixed together. In other cases the date is abbreviated. And in another case they can have non-descriptive filenames, like "R09_0003.mp3" but they are grouped together in a folder that gives a clue on the date/location.

### Examples of possible filenames
- KKS_Janmastami evening lecture_03-09-2018_Slovenia.m4a
- SB 10.3.11 Janmastami class - HH KKS - Slovenia 15.8.17.MP3
- KKS_SB-10-2-18_Janmastami_2006_germany.wma
- KKS_SB-1.8.30-and-Kirtan_Janmastami-Aug-2009_Korsnas-Gard_Swe_CORRUPTED.mov
- 2020-08-12_KKS-Janmastami-SB-10-3_Radhadesh_be.m4a
- 2010-09-02_KKS-Janmastami_zagreb_croatia.mpg
- HH KKS BG 7.17 2008-04-12.mp3
- 2008-01-04-2.mp3
- R09_0004.MP3
- HH KKS SB 3.1.28. 081003.mp3 (in a folder called "HH KKS okt 2008"

## Filename evidence and confidence
The filename provides the best evidence for the type of recording and provides the highest confidence. The second best source is the media table, and the last source is the travel schedule. All three should provide enough information to rename the file according to our filenaming convention.

## mp3 tag information
The MP3 tag information embedded in media files could also provide metadata. The confidence for that data is medium to high.

### Writing tags
The Renamer also writes the tags of the processed copy (mp3, m4a, wma; not video), every time it renames the file, so the tags follow the filename. The fields and rules are in SPEC.md (Renamer, "Tag writing") and docs/references/idv3-tags.md. The Genre comes from the `idv3_genre` column of `category_terms_folder`.

## Travel schedule
The travel_schedule does not provide 100% proof that the speaker/recording was at that location. If there is a date and/or a location in the filename this should always take precedence. In those cases the travel_schedule can be used to provide further proof. The country of a place never comes from the travel_schedule: it comes from the Baserow `place_country` table (see helpers/baserow/SPECS.md).

## Parent (sub)folder evidence
It is possible that the filename won't provide all the required information but the (sub)folder might provide evidence on its location or date. For example: 

The folder/filename could be "KKS DUBEN 2008 MP3/Lekce/06 KKS SB 3.1.25.mp3". In this example the filename does not provide a date, but the parent folder "DUBEN 2008" translates to April 2008. And the subfolder "Lekce" translates to "class". This provides more concrete evidence for the final rename.

## Filename convention (docs/filenaming-convention.md)
All files must follow this strict naming convention. Files that cannot be renamed, due to missing information, should be flagged for further processing. If consecutive tooling provides more metadata the filename should be corrected.

## Confirmed values and enrichment by other tools
What a person saves on the file page or approves in a review is *confirmed*. Later runs of the Renamer keep confirmed values and only fill fields that are still empty (or complete a date that has placeholders).

Other tools call the Renamer with what they discovered, as job parameters:

```python
enqueue(
    session,
    "renamer",
    [file_id],
    dry_run=False,
    params={"evidence": {"what": "BG-2-51", "source": "class-discoverer"}},
)
```

Evidence fields: `when`, `what`, `place`, `place_name`, `cc`, `category`, `verse_tag`, `title`. Evidence takes precedence over the Renamer's own guesses. If it contradicts a confirmed value, the file is flagged for review instead of overwritten.

## Multiple languages
The speaker, Kadamba Kanana Swami, speaks multiple languages; English, Dutch, German, Spanish, Hindi. French. And some recordings have live translations in languages; Czech, Slovak, French, German, Spanish and others). Some filenames also are in different languages, like Czech and others. 


## Move and postfix options
Two options in the Renamer block of the Settings page (decided 2026-11-21; details in SPEC.md, "Renamer options"):
- **Move files instead of copying** (off by default): the original is moved to processed-files after a verified copy, so most of the 15 TB archive can be processed automatically without keeping two copies.
- **Add postfix to processed filenames** (empty by default): when a file is copied, the original left behind is renamed with the postfix (for example `_processed`) so it can be recognised as done. The new copy keeps its clean name. Not used when moving.


## Baserow title (decided 2026-11-29)
- The Baserow `title` is the type, then the content discoverer's title, separated by ` - `: `SB 3.6.6 - Why we need institution and culture`. Until a title exists it is the type alone (`SB 3.6.6`). Same format as the ID3 Title.
- A "with Radha Madhava" phrase in the source name (`S.B. 1.19.31(with Radha Madhava)`) names the kirtan sung before the class, not a title. The filename WHAT keeps it until the Kirtan splitter has split the file, but the title never contains it (`SB 1.19.31`).
- When evidence brings a new `what` without a `title`, the title is rebuilt from that WHAT.
- A tool only fills an empty `title`, with one exception: a title that says only the type (`SB 3.6.6`, `SB 3.6.6 class`, `SB 1.19.31 with Radha Madhava`) is replaced by the fuller title, so the content discoverer's title reaches rows that were made before it ran. A title that says more is a person's and is left alone; the difference is kept as a conflict.
- A kirtan split off a class by the Kirtan splitter gets the title `<mantra> - Class on <verse>` (`Jaya-radha-madhava - Class on SB 3.6.6`), because the mantra alone would be the same title on every kirtan. While no verse is known it gets the same tail as any other kirtan (below) and is completed with the verse once it is known.
- Any other kirtan recording without a verse (a category with type `kirtan`: `Kirtan`, `Nrsimha-pranama`, ...) gets `<type> - <event> <year>, <place>`, e.g. `Kirtan - Janmastami 2015, Ljubljana (6 Sep)` (decided 2026-12-03), because the type alone would be the same title on every kirtan. The event is, in this order: the WHAT words that are not the type (`Janmastami-Bhajanas`); the festival or event category the nearest parent folder names (`JANMASTAMI LJUBLJANA 2015`; not a kirtan, scripture, `Class`, `Various` or `Unknown` category); the category the recording had before the Kirtan splitter filed it under Kirtan. Without an event it is the date and place (`Kirtan - 2015-09-06, Ljubljana`).
- A title a person wrote or a matched Baserow row has is kept. Replaced are a row title that is only the type (`Kirtan`, `Jaya-radha-madhava`) and exactly the date-and-place title the portal writes for that recording, once an event is known.
- The same words with another or no separator (`SB 3.6.6 Why we need culture` against `SB 3.6.6 - Why we need culture`) are a spelling of the title, not a different title: the Renamer corrects it in Baserow (decided 2026-11-29).
- A title that is only the original file name (`2008-01-04-2`, used while the name has no WHAT) is a placeholder: it is never kept as a confirmed value, even when a person approved the form it was in, and the Content discoverer's title replaces it, in the file name evidence and in Baserow (decided 2026-11-29).
