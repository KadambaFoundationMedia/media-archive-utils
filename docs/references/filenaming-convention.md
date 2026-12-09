# Media file naming convention

## Table of contents
- YYYY-MM-DD
- The 3 WWW
- Partial information
- File naming best practices
- Clashes and duplicates
- Correcting messy source names

## YYYY-MM-DD
Each filename **must** start with: **YYYY-MM-DD**  
This is an [ISO date standard](https://en.wikipedia.org/wiki/ISO_8601) 

### Incomplete or missing dates?
Substitute the date with placeholders, YYYY, MM and DD.  
Example: `2015-MM-DD_KKS_Jaya-radha-madhava.mp3` (year known, month and day unknown).

### Reading dates in source names
- **European order first:** a date like `05-09-11` or `11.07.2008` is read as day-month-year. Month-day-year or year-month-day is only chosen when other evidence points to it (the folder name, other files in the folder, the ID3 tags, the travel schedule).
- **ID3 dates are trusted:** a date in the file's ID3 title tag or ID3 date tag is taken as correct unless other evidence contradicts it. When it contradicts the folder name, the file is flagged for review.
- **Travel days:** when the travel schedule has KKS leaving one place and arriving in another on the recording date, the place is left open and both are shown for the review.

## The 3 WWW
Each filename must provide the **WHO, WHAT and WHERE.**   
Do not use placeholders for missing information.

WHO: The acronym of the speaker. This is always `KKS`.  
WHAT: The scripture and verse, plus a short title (see "WHAT" below)  
WHERE: Place and country (ccTLD)

Example 1: 2013-11-14_KKS_SB-9-20-20-27_Vrindavan-in.mp4  
WHO: KKS  
WHAT: SB-9-20-20-27 (Srimad Bhagavatam, canto 9, chapter 20, verses 20 to 27)  
WHERE: Vrindavan-in

Example 2: 2023-01-16_KKS_CC-Raghunatha-das-goswami_Amsterdam-nl.mp3  
WHO: KKS  
WHAT: CC on Raghunatha das goswami  
WHERE: Amsterdam-nl

### WHAT
- Start with the scripture abbreviation and verse, e.g. `SB-9-20-20`, `BG-2-51`, `CC-Madhya-20-154` (see verse-structure.md).
- A sequence of verses is written as the first and last verse: `SB-9-20-20-27` is canto 9, chapter 20, verses 20 to 27 (see "Verse ranges" in verse-structure.md).
- Add the short title from the content-discoverer after the verse, e.g. `SB-9-20-20-Dont-Waste-Time`.
- Recordings without a verse (festivals, seminars, kirtans) use a title or the type only, e.g. `Janmastami-evening-lecture` or `Jaya-radha-madhava`.
- Kirtan files use the mantra type: `Kirtan` (maha-mantra), `Jaya-radha-madhava`, `Jaya-Jaya-Sri-Caitanya`, `Nrsimha-pranama`. Their Baserow title (not the filename) adds what tells them apart: the event a parent folder names, the year and the place (`Kirtan - Janmastami 2015, Ljubljana`), else the date and place.

### WHERE
WHERE has one of three forms:
- `Place-cc`: the place in Title-case and the ccTLD in lowercase, e.g. `Oslo-no`, `Radhadesh-be`
- `cc`: the country only, when the place is unknown, e.g. `fi`
- omitted, when nothing is known

The ccTLD must be a valid country code (`no` for Norway, `se` for Sweden, `in` for India). When the filename's code contradicts a place that Baserow knows with exactly one country (`oslo_fi`), the code is corrected to the place's country (`Oslo-no`) without a review and recorded in the Baserow `notes`.

The country of a known place comes from the Baserow `place_country` table (e.g. `Brno` → `Czech-Republic` → `cz`); general places such as `Zoom-livestream` or `Home-program` have no country there, so the file's own evidence decides. The travel schedule only says where KKS possibly was on a date; it is not where a new place is added. The "New place" flag tells you to add the place as a `place_location` option in Baserow.

Other spellings of a place are kept in the `aliases` column of `place_country` (column `Aliases` in Baserow, semicolon-separated, e.g. `New-Radhakunda-Dham;NRK` on `ISKCON-Korsnäs-Gård`); the Renamer maps an alias to its place. A hand-written alias wins over a real place of the same name.

When a file names no place or country, the Renamer may take the country from the other files in the same folder: if the places they name are all in one country, that country is used (e.g. `cz` for the files next to `03 BRNO LEKCE.mp3`). The city is left out until it is known.

### WHAT from the folder
When the filename gives no WHAT (`R09_0008.MP3`, `ZOOM0001.MP3`) but a parent folder matches a category in `category_terms_folder` (`Vyasa puja 2015` gives `Vyasa-puja`), that category is the WHAT: `2015-MM-DD_KKS_Vyasa-puja.mp3`. Several files of one folder get `-2`, `-3` (see clashes below). Scripture categories (`SB`, `BG`, `CC`) are not used this way, because they need a verse.

Category words are matched against the `filename_terms` of the Baserow `category_terms_folder` table, in filenames and in parent folder names alike. To make a word such as `Lekce` mean a category, add it to that table; do not add it to the code. A folder like `Lekce`, `Lecture` or `Class` gives the `Class` category: a recorder file in it becomes `2008-04-DD_KKS_Class.mp3` and is filed in the `class` folder until the class-discoverer finds the real type.

### Language and country words
Words that mean a language (`GER`, `deutsch`) are in the Baserow `language_terms` table (`language`, `aliases`), and country words (`Holland`, `UAE`, `Cesko`) in `country_terms` (`country`, `aliases`, `ccTLD`). A place that is no real location, or that has no single country, is ticked `not_place` or `no_country` on its `place_country` row. Add words there, not in the code.

### Summercamp
Summercamp is a row in the Baserow `category_terms_folder` table, with its spellings (`summercamp`, `summer camp`, `Summer-camp`) as terms. A name or folder with one of them is in the `Summercamp` category, unless the filename has a book and verse; the book's category then wins. A recorder file in a Summercamp folder is named from the folder (`2012-07-DD_KKS_Summercamp_rs.mp3`), like `Vyasa-puja`.

## Partial information
A file is always renamed with whatever is known. A WHO, WHAT or WHERE that is not known is left out, never replaced by a placeholder; only the date uses placeholders.

| Known | Filename |
|---|---|
| Date only | `2008-01-04_KKS.mp3` |
| Date and country | `2011-08-20_KKS_fi.mp3` |
| Year, kirtan type | `2015-MM-DD_KKS_Jaya-radha-madhava.mp3` |
| Everything | `2013-11-14_KKS_SB-9-20-20-27_Vrindavan-in.mp4` |

## File naming best practices
* The separator between WHEN, WHO, WHAT and WHERE is always an underscore.  
* The inside separator  of WHEN, WHO, WHAT and WHERE is always a hyphen.  
* File names should be short but descriptive (between 25-128 characters)  
* Titles should be short and conscise  
* Use only 1 dot in the filename  
* File extension must be lowercase  
* The extension follows the file's real format. Split and trimmed files keep the source codec, so a `.wma` source gives `.wma` outputs.
* Avoid special characters or spaces in a file name like:  **\!@\#\$%^&\*()+=\[\]{}\\|:;”‘\<\>?/**

## Clashes and duplicates
- Recordings from the same day are told apart by their WHAT (e.g. a morning SB class and an evening BG class).
- If a different file already has the exact same name, add `-2`, `-3`, ... before the extension, e.g. `2018-01-09_KKS_SB-9-20-20_Vrindavan-in-2.mp3`. The file is noted, not flagged: a review would block the later tools (decided 2026-12-09).
- If a file with the same name and the same size already exists, save it with `_duplicate`, e.g. `2018-01-09_KKS_SB-9-20-20_Vrindavan-in_duplicate.mp3`.

## Correcting messy source names
Source names in the archive are often inconsistent. The tools check each part against known values (ISO country codes, places in the Baserow `travel_schedule`, Baserow categories and verse patterns):
- **One valid correction:** it is applied and recorded in the Baserow `notes`, e.g. `oslo-noi` becomes `Oslo-no`.
- **No valid correction, or several:** the file is flagged for review.
- **Parts with no meaning:** sequence numbers and recorder names from the source (`-2`, `ZOOM0004`, `R09_0003`) are not kept in the new name, except when another recording would get the same name: a file whose name gives no WHAT then takes its source name as a stand-in title (`2015-MM-DD_KKS_Vyasa-puja-ZOOM0004.mp3`) until a later tool finds the real WHAT. The original name is always kept in the local database and in Baserow.
- **Glued words are split:** `RadhastamiBhajanas` becomes `Radhastami-Bhajanas`, `RadhaMadhava` becomes `Radha-Madhava`.
- **Honorifics and recorder words are dropped:** `HH`, `Kadamba Kanana Swami` (that is the WHO), `STEREO`, `clean`, and `edited` / `unedited` (the mark of an audio-edited recording). At the end of a name such a word is never read as the place: `..._Sydney_edited` is in Sydney. Names of other people keep their honorific (`Suhotra-Maharaja`).
- **Generic words next to a verse are dropped:** `SB 3.1.20 class` gives `SB-3-1-20`. The words are the terms of the `Class` row in `category_terms_folder` (Lekce, Lecture, Class, Lezing, Vortrag, predavanje...). Without a verse they stay (`Janmastami-evening-lecture`).
- **Places use their short name:** the Baserow place `ISKCON-Ljubljana` is written `Ljubljana-si`; when the Renamer reads source names, known spellings are mapped (`Praha` to `Prague`, `Koln` to `Cologne`, `Rdesh` to `Radhadesh`); they are the `Aliases` column of `place_country`.
- **On the file page a place is chosen from the Baserow places:** `Amsterdam` and `ISKCON-Amsterdam` are separate options; a place Baserow does not know is marked "(not in Baserow)" with a suggestion for the place it may mean.
- **Another speaker in the name** (`SNS`, `BVS` instead of `KKS`) is flagged for review, because WHO is always `KKS`.
- **Repeated corrections:** a correction reviewers make the same way at least 3 times becomes a rule, so it is applied automatically from then on.
