# Changelog

All notable changes are recorded here. The project has one version number (`mam/__init__.py`,
shown by `mam --version` and in the portal footer). It follows [Semantic Versioning](https://semver.org/):
a new tool or feature raises the minor number, a fix raises the patch number, and a change that
breaks stored data or commands raises the major number. Each entry names the component it touches.

## [Unreleased]

- Media manager: a power mode icon in the header (Mac only) shows and switches Low Power Mode, so processing can run at full power. Switching asks for the Mac password and changes only the power source in use (adapter or battery).

- Renamer: a name that another recording already has (two versions of one class, files of one camp) gets `-2` and a note, no longer a review.

- Renamer: recorder files that would get the same name (`ZOOM0002`, `KKS168`, `R09_0003`) now take their source name as a stand-in title instead of `-2` plus a review, so they are no longer flagged and the next tool can run; the later tools replace it.

- Renamer: a country code Baserow does not have (`Serbia-Summercamp_sr`: `sr` is Suriname) is corrected from the country word in the name (Serbia, `rs`) instead of flagged.

- Media manager: every dropdown (file list filters, Action menu, Settings, file page and review forms) is now searchable and has a reset (x) button that puts it back to its default. One shared component, so new dropdowns get it automatically. The separate clear buttons of the select filters are gone; the x replaces them.

- Media manager: Save on the file page no longer fails with "database is locked" (the rename's database write was left open while the tags were recorded through a second connection).

- Media manager: saving a converted MP3 on the file page no longer fails with "database is locked". Save renamed the WAV master through its database session and then tagged the file through a second one, which waited 30 s and failed. Save now commits before tagging and writing Baserow.

- Media manager: the file page of a converted MP3 no longer says "the extension must stay .mp3" and blocks Save: the form started from the WAV's saved name (`.wav`). Its filename now always takes the file's real extension.

- Media manager / Renamer / MP3 maker: converting a folder of WAVs no longer fails with "database is locked". The Renamer, running on a converted MP3 that has a WAV master, kept a database write open while it tagged the file through a second connection, so it waited 30 s, failed, and blocked every other job meanwhile (9 of 15 conversions and all their Renamer runs failed on 2026-12-06). The MP3 maker also removes a half-made MP3 when it fails, so a retry is not refused.

- Media manager: a converted MP3 now shows the status **Convert to MP3 Done** instead of the Renamer's "Renamer Done"; only running the Renamer itself gives "Renamer Done". The status is in the Status filter.

- Media manager: the Review page has a checkbox per open review (and select all) and an **Approve selected** button that approves each ticked review as proposed. Renamer, Content discoverer and Kirtan splitter reviews are approved; a Class discoverer or Class trimmer review (a person's look is needed) or a review that fails its checks is left open and named in the message.

- Media manager: a **Delete original** button in the Dangerous block of the file details page does what Delete does and also moves the original file to the Trash (with its own confirmation).

- Waveform: the zoom has a minus and a plus button around the slider; each click zooms 10%. The page opens with the whole recording visible (100%), also on a cut review.

### MP3 maker
- A damaged WAV is repaired first (new `mam/helpers/wav_repair.py`): a recording that lost its header (and its first minutes, as `R09_0019.WAV`) or has wrong chunk sizes no longer fails the later tools with "ffprobe cannot read". The empty start is left out, the damaged copy is kept in the work folder, the original is untouched.

### Media manager
- Delete removes the file from the media manager and its Baserow row (when the Baserow writes switch is on and no other file uses the row), besides moving the copy to the Trash. Before, the record stayed as `Deleted`, the Baserow row stayed and nothing could be run on the file again. The details page has the Delete button in a new **Dangerous** block at the bottom; a file marked `Deleted` earlier is removed by deleting it again.
- File list: every row has a play button (icon, tooltip "Play") that plays the file in the list without opening its page; one file plays at a time, the button turns into pause while it plays. WMA and video play through the same small mp3 preview as the waveform.

### Content discoverer
- The place check accepts spelling variants and diacritics (`Vṛndāvana` for `Vrindavan`) and the place's Baserow aliases, so such descriptions no longer go to review.

- Audio optimizer: when the encoded result peaks above -1 dBTP (the MP3 encoder can push a pure gain over it), the recording is encoded again from the source with the peak limiter, instead of keeping a result that fails its own check.
- Class discoverer: a range of verses explained together (BG 14.22-25) was rejected as "BG 14.25 is not on vedabase.io"; the first verse of a range must exist, the last may share its page.
- Class discoverer: a chapter said as "the 14th chapter" is read, so "reading from the Bhagavad-gita ... the 14th chapter ..., text 22 to 25" is found as BG 14.22-25 (it was not seen as an announcement at all).
- Command line (`mam <tool> <file>`): only the jobs of the given files are run. A run beside a working media manager took over its queue and ran its jobs a second time, so they failed. A file the media manager still has a job for is refused.
- Class discoverer: the loudness step writes its temporary file under a name of its own, so two jobs on one recording no longer delete each other's file ("No such file or directory ... .gain.mp3").
- Media manager: the CPU, GPU, memory and temperature bars in the top bar are off by default. The Settings option *Show CPU, GPU and memory in the top bar* (General) turns them on; while off they are hidden, the page does not ask for them and nothing is measured for them.
- Renamer: `_edited` (the mark of an audio-edited recording) is dropped from names instead of being read as a new place, so `..._BG-8-19-Sundayfeast_Sydney_edited` gives the place Sydney. A dropped word at the end of a name (`_unedited`, `_clean`) is never taken as the place.
- Class discoverer: the second close listening also runs when the likely verse is heard less than a minute before the end of the first 200 s, because the verse runs past them (SB 3.6.6).
- Class discoverer: when the first pass of the chant search hears a likely verse (60%) later than the first 200 s, the Sanskrit is listened to closely once more at that moment, so verses chanted late (SB 1.19.31, SB 3.6.6) are found too.
- Class discoverer: the search by chanted Sanskrit also uses the closer listening of the opening (files 02 and 04 are found at 92% and 87%), asks for 85% when the filename names no book, and a verse found only by its chanting goes to review instead of renaming the file.
- Class discoverer: when no verse is announced, said as numbers or read as a translation, the verse is found by its chanted Sanskrit: the consonants the Sanskrit model heard in the first 15 minutes are compared with every verse in the cache (a quick pass, then line by line), and the verse must be confirmed by its chanting and clearly beat the next one.
- Class discoverer: the verse search by what is said also needs at least 8 matching three-word sequences, so a few everyday phrases cannot name a verse (CC Adi 2.113 at 4 of 13); `SB 3,1` in a filename narrows the search like `SB 3.1`.
- Class discoverer: the search for a verse by what is said ignores the maha-mantra words (a translation that quotes the mantra matched ordinary chanting, e.g. CC Antya 9.56 at 56%), needs a translation of some length, and is narrowed by a canto or chapter the filename names without a verse (`SB 3`, `BG 6`).
- Vedabase helper: new command `uv run mam vedabase-epubs <folder>` reads the verses (Sanskrit, synonyms, translation) of Prabhupada's `bg.epub`, `sb-canto-*.epub` and `cc-*.epub` into the verse cache, so SB and CC verses can be found by what is said without crawling vedabase.io. Verses already cached are kept; a cached "not found" (a verse range has no page on vedabase.io) is replaced. The search can be narrowed to a canto or chapter.
- Vedabase helper, Settings: the delay between vedabase.io requests is 3 seconds by default (was 10, the crawl delay vedabase.io's robots.txt asks for) and can be set from 1 second; the Bhagavad-gita download takes about 35 minutes.
- Class trimmer: a class whose speaker names no book before the verse starts at the numbers said before the chanting (else the chanting); without a heard translation only repetitions within 5 minutes of the chanting are trimmed.
- Class trimmer: without a heard synonyms or English translation (a Czech translator speaks instead) no repetition of the verse is trimmed and the file goes to review, so the translator is no longer cut as "repeated verse" (BG 6.5).
- Class discoverer, Vedabase helper: with no verse announced, the verse is found by the translation the speaker reads, compared with every verse in the vedabase.io cache. New command `uv run mam vedabase-corpus bg` fetches all 700 Bhagavad-gita verses once (about two hours).
- Class discoverer, Sanskrit speech helper (new): chanted verses and prayers are heard with a model made for Sanskrit (Su-śrotā) instead of a second Whisper hearing as Hindi. Many more verses are recognised, the opening prayers and mantras that Whisper garbled or dropped are written in proper spelling, and Sanskrit only confirms a verse near its announcement. Needs the model of about 138 MB, downloaded once (`uv run mam sanskrit-model`, or on first use).
- Class discoverer: a verse the speaker only gives as numbers ("Ok, six five") is found and checked on vedabase.io, and a filename verse that is neither announced nor heard in the recording now goes to review instead of being kept.
- Media manager: Reset on the Settings page runs in the background (deleting many Baserow rows took minutes with the page loading). The Reset block shows the step and a progress bar, and every page shows "Reset: <step> (n%)" in the status banner; the outcome is shown in the block when it ends. Refusals (jobs running, writes switch off) still show at once, and no job can be queued during a reset.
- Class discoverer: chanted Sanskrit only confirms a verse when heard near the announcement, so a chance resemblance later in the class cannot rename a file.
- Class discoverer: the chanted verse is listened to a second time as Hindi, which hears Sanskrit far better; it confirms more verses, and the lines of a confirmed verse are written in the transcript with vedabase.io's spelling instead of the garbled text (adds about 1 to 2 minutes per class). A re-run that needs no review closes the older review.
- Content discoverer: a long class (over about 25 minutes of speech) is read part by part: the model writes notes per part, then the title, themes and description from the notes. A failed title shortening no longer fails the job.
- Class discoverer: "the third canto, first chapter, text 21" was read as canto 1 (the `first` after `canto` was taken as the canto), so `SB-3-1-21` was flagged against a made-up `SB-1-1-21`; an ordinal before the word is now its number. A verse the speaker announces and vedabase.io confirms (translation or chanted Sanskrit) now corrects a filename whose verse is not heard in the recording, without a review; both heard, or neither, still goes to review.
- Content discoverer: a long class no longer fails with "The model's answer was cut off"; the answer limit is 16000 tokens (thinking counts towards it).
- Kirtan splitter: the usual length of a kirtan is now two settings, shortest and longest (default 3 and 120 minutes; it was 3 to 35), so long kirtans before a class are no longer sent to review for their length alone.
- Class trimmer, Speaker profile helper (new): quiet audience speech is found by the voice instead of by "any questions?" and pauses, so discussions are covered. Every audience passage is measured in LUFS against the speaker and raised to within 2 LU (at most 12 dB on its own, limited where peaks need it); unsure passages wait for a person. The review lists every passage with a play button, a Raise switch and an editable gain. Needs a speaker model of about 101 MB, downloaded once (`uv run mam speaker-model`) and kept in `~/.mam/models/`.
- Media manager, Class trimmer: **Approve and trim** no longer hangs the portal. The cut and the audience-question gain run as a background job; the page returns at once and the status banner, file list and Jobs page show what the trimmer is doing with its progress. The file is locked until it is done, and a failed or stopped job changes nothing and leaves the review open.
- Media manager, Kirtan splitter, Class trimmer: **Approve and split** and **Undo trim** are background jobs too, with the same rules. Approved jobs have a worker of their own, so they never wait behind transcriptions or a batch.
- Media manager: saving, running, deciding and the Settings actions no longer stop other pages from answering while they work.
- Class trimmer: listening to the edges says which part it hears (`Listening to the opening 12/48`).
- Renamer, Kirtan splitter: a kirtan title with an event also has the day, so two kirtans of one festival differ (`Kirtan - Janmastami 2015, Ljubljana (6 Sep)`); the earlier form without the day is replaced.
- Renamer, Kirtan splitter: a kirtan title names the festival or event of the parent folder instead of the date (`Kirtan - Janmastami 2015, Ljubljana` for a recording in `JANMASTAMI LJUBLJANA 2015`), with a comma before the place; without an event it stays the date and place. A split kirtan's title no longer ends in the country code.
- Class trimmer: the review page has a waveform editor. Sections are regions with a KEEP/TRIM button, boundaries can be dragged, nudged, set at the playhead or typed, a section can be split (to trim something in the middle) or merged with its neighbor, each boundary can be auditioned, and **Preview** plays without the trimmed parts. An invalid time is marked and nothing is sent; a refused approval keeps your edits.
- Class trimmer, Kirtan splitter: a time typed with a colon before the milliseconds (`00:01:31:575`) is read correctly; it was read as 1 h 40 min, and approving cut away most of a class. Anything that is not a time is now refused with a message.
- Class trimmer: an approval is refused, with nothing cut, when rows overlap or leave a hole, do not reach the ends of the recording, or would cut more than half of it without the new **Cut more than half** tick.
- Media manager: every waveform shows the playhead time with a **Copy time** button, to paste it into a time field.
- Renamer, Kirtan splitter, Content discoverer: a Baserow title that is only the kirtan type (`Kirtan`, `Jaya-radha-madhava`) is replaced by the distinctive title the next time the Renamer runs; a kirtan split off a class without a verse is titled `Jaya-radha-madhava - 2015-09-05 Ljubljana` and gets `- Class on <verse>` once the verse is known.
- Renamer: a kirtan recording without a verse gets a distinctive Baserow title, the type then the event, year and place (`Kirtan - Janmastami 2015 Ljubljana`); without an event the date and place (`Kirtan - 2015-09-05 Ljubljana`). A person's or a Baserow row's title is kept.
- Vaisnava calendar helper (new), Renamer: the Renamer now reads the Vaisnava calendar export (`docs/references/vaisnava-calendar-amsterdam-export.ics`). A recording whose name gives no WHAT, on a day with a festival that is a category in `category_terms_folder` (Janmastami, Radhastami, ...), gets that festival as WHAT and category (evidence only, never over a WHAT or a specific category), and a date that could be read two ways is read as the one on which the festival named in the filename or folder falls.
- Media manager: the file page of a derived file (a split-off kirtan, the class audio of a video) opens again instead of failing with an error; it shows the waveform and details, without the name form.
- Media manager: an entry with more than one file (a WAV master, a split-off kirtan, the class audio of a video) has an icon with the number of files in the file list (the tooltip says what they are), and the Details block on the file page lists them under Files; a derived file's page links back to its entry (Part of). This replaces the "WAV master" and "Derived files" parts under More.
- Kirtan splitter, Class trimmer: tests now cover that the WAV master is cut and trimmed with the MP3's times (and Undo trim restores both).
- Media manager: a recording with a WAV master is one entry in the file list (the MP3); the WAV is no longer a row of its own and is shown as "WAV master" on the MP3's file page.
- Kirtan splitter, Class discoverer, Content discoverer, Class trimmer: no tool runs on a WAV master any more (it is Skipped; the tools decide on its MP3). Selecting a WAV and its MP3 together used to run the splitter on both: the WAV was cut twice (the master ended as an empty 78-byte file and the kirtan master held the class) and the Class discoverer then measured silence on it. The Class discoverer also says "the transcript is empty" instead of "unreliable (0% repeated)" when nothing was transcribed.
- MP3 maker: the live status now says "Converting to MP3".
- MP3 maker: the MP3 made from a WAV now appears in the file list as its own file next to the WAV (with the WAV's date, title, place, category and Baserow row); the WAV becomes its master, is Skipped and cannot be saved by hand, and in a pipeline the MP3 goes on with the next tool. The file page of a converted WAV no longer says "the extension must stay wav".
- Convert to MP3 (the MP3 maker's menu name), Renamer: a WAV that is the twin of an MP3 is now always placed next to it as the master, also when the MP3 was approved or renamed first (the Renamer's "nothing new" shortcut skipped it); running Convert to MP3 or the Renamer on such a WAV places it, and the file list shows its master name instead of the old name.
- MP3 maker (new), Renamer: the Renamer only renames again and is fast: a WAV is renamed as a WAV, and the MP3 of a recording that only exists as a WAV is now made by the new MP3 maker step right after it (Action menu, `mam mp3-make`, part of the pipeline; 320 kbps, the WAV stays as the master). A WAV and an MP3 of one recording are now matched when the names only share their date and number (`150905_0124_initiation.wav` and `150905_0124_D_initiation.mp3`) and the lengths agree, so the WAV is kept as the MP3's master instead of getting its own row or a `-2` name. A WAV review can be approved again ("the extension must stay .wav" no longer blocks it).
- Renamer, Kirtan splitter, Class trimmer: WAV masters. A recording with a WAV keeps the WAV as its master next to the MP3, and the MP3 is what the tools work on and distribute. A WAV next to its MP3 (same folder and name, same length) is kept as the master of that MP3 and gets no row of its own; a recording with only a WAV gets its MP3 made at 320 kbps. Splits and trims cut the WAV with the same times, renames, Reject, Exclude and Delete follow it, and the new Baserow column `audio_wav_location` holds its path. Loudness gain changes only the MP3.
- Media manager, Renamer: choosing an existing Baserow row in a review or on the file page now fills title, tag, category, date, place, country and languages from that row (the filename follows), and Save or Approve no longer replaces the row's title with the title guessed from the filename (it overwrote row 2334 `Janmastami evening lecture ...` with `janmastami`). A title the person types still wins.
- Renamer: when a file is matched to an existing Baserow row, the portal now shows that row's title (and tag, when the filename has no verse) instead of a title guessed from the filename, so a Save no longer overwrites the Baserow title (`initiation` over `Initiations ISKCON-Ljubljana`). Run the Renamer again on an already matched file to refresh it.
- Renamer: an existing Baserow row on the same date is no longer silently duplicated. Title words match ignoring plurals and near spellings (`initiation` finds `Initiations ISKCON-Ljubljana`), dates inside a title and `ISKCON` are ignored, and when a row of the same date has the same category (or title or verse) but is not a clear match, the file goes to review with those rows to choose from instead of creating a new row.
- Kirtan splitter, Renamer: a WAV (or FLAC) recording named `.mp3` is now recognised by its content. Cuts are written in the real container (Approve and split no longer fails with "ffmpeg failed (234)"), and new names get the real extension (`.wav`). A copy already named `.mp3` is still cut correctly; run the Renamer on it to correct the name.
- Kirtan splitter: an introduction before the kirtan (up to 10 minutes of talk) no longer counts against the music share, so a recording with a spoken introduction is no longer taken for a class (Janmastami Ljubljana 2015), and a short talk between kirtans (followed by music, not by a class) no longer ends the kirtan (Srila Prabhupada appearance day 2015: the cut moves from 35:04 to 58:39).
- Renamer: a file whose content is not what its extension says (a WAV recording named `.mp3`) is no longer given ID3 tags; the tags used to be put in front of the WAV data and the copy could not be decoded any more (the Kirtan splitter failed on it). The file is copied and renamed as before; the tag step gives a warning.
- Class trimmer: a recording without a verse now ends shortly after the last real talk. Words Whisper makes up over applause or noise no longer count (a voice check on the last 10 minutes, also for the closing words of verse classes), and the last 2.5 minutes are listened to again. More than 2 minutes of sound after the talk goes to a person.
- Class trimmer: untrimmed copies are named after their recording and checked before Undo trim, which refuses a copy that is not this recording (after a reset an old copy of another recording could be kept and put back). A reset that removes the processed copies removes them too.
- Renamer: when a later tool finds the verse or title of a file that has no Baserow row yet, the existing row is searched again with it, so a recording is not given a second row. A file that already has a row is never moved to another.
- Content discoverer: words the speaker actually used (such as "swollen ego") are kept as spoken in titles, topics and descriptions (prompt `content-9`). A re-run asks the model again.
- Audio quality: the score now follows the share of [unclear] words (100 minus 35 per percent above 1.9%), fitted to your by-ear scores of four recordings; it is provisional until more files are scored.
- Audio quality: the score now also reaches Baserow when the media row is created after the Class discoverer ran (the Renamer includes it).
- Audio quality: the class discoverer gives each recording a clarity score (0 to 100) from how sure Whisper was of the words, marks recordings with many [unclear] stretches as poor audio, shows both on the file page, adds an Audio: Poor filter to the file list and writes the score to the Baserow `audio_quality` column when it exists. No extra processing time.
- Transcription: words Whisper was not sure of show as `[unclear]` in the transcript file and in what the content discoverer reads, instead of an invented guess (Settings, Class discoverer: "Mark [unclear] below certainty", default 0.4, 0 is off). Run the Class discoverer again on a file to transcribe it with this; transcription takes about 60 to 80% longer while it is on.
- Class trimmer: much faster listening. The transcript places the parts, and only the short stretches around the cuts are transcribed again; the whole opening is listened to only when a part cannot be found.
- Class trimmer (step two): quiet audience questions are raised in the same step. After the speaker announces question time, a quiet turn that follows a pause and is a question (or is answered at the speaker's own level) gets the gain it needs (at least 3 dB, at most 12 dB; more, a peak over the ceiling or too short a pause means no gain and a note on the review page). One re-encode at the source codec; the loudness is checked afterwards and corrected only when it is outside -18 LUFS +/-1 LU. Approve and trim applies it; Undo trim puts the untouched copy back.
- Class trimmer: the oblations are trimmed up to about a second before the class is spoken again; waits longer than about 2 s between the main sections are proposed for trimming (about 1 s stays); a closing "thank you very much" in the last minutes ends the class when no "ki jaya" is heard. Tuned on a third reviewed class (BG 2.51).
- Class trimmer: new section detection, tuned on two reviewed classes (within 1.5 s per boundary). It listens to the opening and the end again in short pieces cut at the speaker's pauses, ends the speaker's verse when its first line returns, starts the synonyms at the first word with its meaning, ends the oblations with the Hare Krishna mantra and cuts one second after "ki jaya". It now runs on the transcription worker and takes a few minutes. Trim without review stays off.
- Class trimmer: no trim is applied without your approval until the detection is tuned on real recordings (Settings, Class trimmer: "Trim without review", off by default). A dry run now finds the transcript by the audio's hash.
- Class trimmer (step one): finds the sections of a class from its transcript and trims the ambience, opening mantra, repeated verse and oblations by stream copy. It cuts on its own when the announcement, chanting and translation are found, otherwise the file goes to review with editable sections. The untrimmed copy is kept and Undo trim puts it back. `mam class-trim <file>`. The audience-question gain comes in step two.
- Media manager: a Duplicates page (Settings) lists Baserow media rows that look like one recording, with a merge button per group (keep one row, fill its empty fields from the others, delete the rest).
- Media manager: approving or saving a name with no WHAT no longer creates a Baserow row either.
- Renamer: no Baserow row is written while the recording has no WHAT; it is written once a later tool or a reviewer finds the WHAT (prevents duplicate rows).
- Renamer: a name with no WHAT is no longer sent to review by default (Settings, Renamer: "Review files with no WHAT"); the later tools find the WHAT.
- Media manager: a reset always refreshes the copy of the Baserow data, and an optional checkbox deletes the Baserow media rows the portal created (needs the Baserow writes switch on).
- Content discoverer: titles may have 6 meaningful words with articles, conjunctions and prepositions free (9 words in all), so "Ego and the Need for a Guru" fits.
- Content discoverer: "Overwrite existing Baserow values" now also replaces the row's category and other name fields.
- Renamer: a Baserow row that was deleted (but still in the cached media index) no longer fails the run; the cache is refreshed and a new row is created.
- Content discoverer: the kirtan split off a class gets "Class on <verse>" in its title (and Baserow row) once the verse is known, also when the split ran before.
- Content discoverer: titles are now in Title Case (Chicago style) and the prompt asks for natural English word pairings (no "swollen ego"); filename titles follow (`Dont-Waste-Time`).

### Changed
- Header: the Claude API token count is gone; it shows the dollars and the credit icon only.
- Header shows dollars only. The Settings options Price per million input/output tokens and Euros per US dollar are gone: prices come from a built-in list per model. The credit option is now called Claude API credit (USD) with a plainer help text.

### Added
- Header: a battery icon next to the Claude API total that goes green, light green, orange and red as the credit set in Settings is used up.
- Claude API credit warning on every page: a red banner when the API refuses a call because the credit is used up (gone after the next successful call), and an orange one when the spend tracked in the portal reaches 80% of the new Settings option Claude API credit loaded (Content discoverer).
- Header: the total euros and tokens spent on the Claude API by the Content discoverer (all time, every page). The Settings page has a new option, Euros per US dollar, for the conversion.

### Changed
- Header: the Claude API total shows dollars first, like the Anthropic Console, then euros (`$1.35 (€1.16)`). Edwin compared the euros with the Console's dollars; the dollar totals were already the same. Answers that the API billed but the tool could not use are now counted too.
- Status banner: it is now on every page while a job is queued or running (it used to exist only on the page that was opened right after an action, and was gone after the first click on a menu link). It also appears by itself when work is queued from elsewhere.
- Content discoverer: a title that is too long for a filename (more than 7 words) is shortened by asking the model once more, instead of sending the file to review.
- Review page: Approve, Reject result and Exclude file are disabled once clicked and stay disabled until a field is changed, so a second click no longer asks the server to decide a review that is already decided.
- Class discoverer: the loudness step shows real progress (measuring, adjusting, checking) from ffmpeg's own progress instead of staying at 2% and then jumping to 100%. The recording is also measured once, not twice.
- Content discoverer: descriptions no longer all begin "During a class on ..., recorded on ... in ...". The class, date and place are still always in the description, but the opening and the wording vary (prompt `content-5`).
- A Baserow title that has the right words but no separator (`SB 3.6.6 Why we need culture`) is corrected to `SB 3.6.6 - Why we need culture` when the Renamer writes the row.
- The random check is gone from every tool (Kirtan splitter, Class discoverer, Content discoverer) and from the Settings page: a result the tool is sure about is no longer sent to review at random.
- Baserow title is now `SB 3.6.6 - <title>` (the type, then the Content discoverer's title; the same as the ID3 Title). A kirtan split off a class gets `Jaya-radha-madhava - Class on SB 3.6.6` instead of only the mantra.

### Fixed
- Review form: a title that is only the file name (`2008-01-04-2`) is replaced by one built from the WHAT (`BG 2.51 - The swollen ego ...`), so approving an older review no longer writes it back.
- Renamer: the original file name used as a title while a name has no WHAT (`2008-01-04-2`) is no longer treated as a value a person confirmed, even after an Approve. The Content discoverer's title now replaces it (before, the file went to review with "maced set it to 2008-01-04-2"), also in Baserow. The review form takes the later WHAT, filename, category, tag and title instead of the older confirmed values, so approving no longer renames the file back.
- File page: Save no longer fails with "database is locked" (500) when the Content discoverer's themes or description were edited. The Baserow write was made while the page's own database session still held a write lock, so its log entry could not be stored.
- Content discoverer: a topic that is left out (more than 2 words, too broad, more than 5 topics) no longer sends the file to review; it is noted with the results. The prompt now tells the model never to join two subjects with "and" in one topic (`content-4`).
- Content discoverer: its title now reaches an existing Baserow row whose title only says the type (`SB 3.6.6 class`, `SB 1.19.31 with Radha Madhava`); before, the row kept the old title because tools only fill empty fields. A title that says more is never replaced.
- Renamer: `with Radha Madhava` in a source name (the kirtan sung before the class) is no longer part of the Baserow title.
- Pipeline: a step no longer starts on a file while the Renamer is still queued or running for it. After a split the next step (loudness, then the Class discoverer) opened the old file name and failed with "No such file or directory".
- Renamer: ID3 tags can be written to .wma files again (the removal of an old field failed with "pop expected at most 1 argument"), and the result no longer says "tags written" when they could not be written.

### Added
- Settings, block "Content discoverer": **Overwrite existing Baserow values** (on by default). While Baserow writes is on, the Content discoverer replaces themes and description that Baserow already has instead of sending the file to review. Off: the old behaviour.
- Stop icon ("Stop processing") in the live message about queued work, next to each file in the list that is being processed, on the file page and on the Jobs page: queued jobs are cancelled at once, a running job ends right away (also during ffmpeg or the transcription) without leaving half-written files, and the file gets its earlier status back.
- File details page: after the Content discoverer ran, the themes and the YouTube description are editable fields in the Name and media table form (growing textarea, footer with the current year); Save stores them and writes them to the Baserow row.
- Renamer: the ID3 tags also get Publisher (Kadamba Foundation), Copyright (the recording's year and Kadamba Foundation, as ID3 requires: `2015 Kadamba Foundation`) and the Language as an ISO 639-2 code (`eng`).
- Renamer: writes ID3 tags (title, artist, album, genre, album artist, composer, year, comment) to the processed copy of mp3, m4a and wma files, and updates them whenever the file is renamed again. The genre comes from the new `idv3_genre` column of `category_terms_folder`.
- The header shows CPU, GPU, memory and CPU temperature as labelled bars (CPU, GPU, MEM, TEMP; green below 60%, orange below 85%, red above), updated every 3 seconds. A bar is left out when the system does not report it (a Mac gives no CPU temperature without admin rights).
- The CPU and copy workers scale automatically with the computer's load (Settings: "Scale CPU and copy workers automatically", on by default): one more worker while there is spare CPU and memory and jobs wait, one fewer when it is busy. The worker counts are the maximum.

### Changed
- The Stop icon in the live message about queued work now sits on the left, right next to the spinner, instead of at the far right.
- The live message about queued work says which tool is doing what while it runs, for example `Kirtan splitter: listening to the recording (music or speech)` or `Renamer: copying and renaming the file`, with the file's name and how many jobs wait. The Renamer now reports its steps, and the Stop and close icons are level with the text.
- Nothing is written to Baserow while the Baserow writes switch is off: this now also holds for saves and approvals on the file page (Renamer, Content discoverer, and adding a place to place_country). They are only logged and the values are kept in the local database. Before, a person's save or approval wrote live and could replace existing values.
- Content discoverer: "Results checked first" is 0 by default, so no result is forced into review (a reset started the count again).
- Content discoverer titles: 6 words at most, a 7th only when the grammar needs it (a 7-word title no longer goes to review). New prompt version, so earlier answers are asked again.
- A tool no longer starts on a file while an earlier tool's review of that file is still open (for example the Content discoverer on a file the Kirtan splitter flagged). The Action menu says how many files were not queued.
- The Class discoverer's loudness step now runs as its own job on the CPU pool (many files at once) and queues the transcription, which stays one at a time on the ML pool. Loudness no longer waits behind a transcription.

### Fixed
- ID3 Comment: the loudness gain, the cuts and the video audio extraction (ffmpeg) turned the Comment into a second `comment` field; the standard Comment (date, place, country) is now kept.
- Content discoverer: the file details page shows the themes, title and YouTube description after the review is approved (and for results that needed no review).
- Content discoverer: a review now shows the themes and description Baserow already has, with the "Replace" boxes, also for the first checked results. Before, an approval silently kept the old Baserow values and said the new ones were written; the message now says what was written and what Baserow kept.
- Content discoverer: adding the title to the filename keeps the status "Content discoverer Done" (it became "Renamer Done"); an unchanged description is no longer recorded as edited; `<current year>` in the YouTube footer is replaced by the year, like `{year}`.
- The Class discoverer no longer fails with "No encoder configured for source codec 'ac3'": AC3 and E-AC3 tracks can be adjusted, and a video file's sound is only read, never rewritten (a video is never edited).
- The Settings page no longer warns about a place option that is only another spelling (an alias) of a general place without a country, such as `Sumercamp` for `Summercamp`.

### Safety
- An empty folder setting in `.env` (for example `MEDIA_IDENTICAL_FILES_PATH=`) now means the default folder; it used to become the repository folder, which made the Settings page count the whole repository as processed copies. The reset also refuses any folder that is or contains the repository or the folder of the local database.

### Settings
- The Settings page spreads its blocks over both columns: the tool blocks on the left in pipeline order (Renamer, Kirtan splitter, Class discoverer, Content discoverer, as in CONTRACTS.md; the Class trimmer joins when it is built), and Review, General, Advanced, Current settings and Reset on the right.
- `.env.example` is shortened to the private values and paths; the other options are set on the Settings page. The test now checks that every key in it is a real setting.

### Content discoverer
- New tool: reads the class transcript and writes 1 to 5 themes, a short title and a YouTube description (with the footer and the current year). Run it from the Action menu or with `mam content-discover <file>` (dry run by default; a dry run asks the model once and caches the answer, so the real run is not billed again).
- The themes, description and `youtube_desc` go to the Baserow media row (empty fields only; a different existing value goes to review). A class with a verse and no title gets the title in its filename through the Renamer. A recording without a verse keeps its filename.
- The first 20 results (Settings: "Results checked first") are reviewed on the file page, where the themes, title and description can be edited; after that it works alone, with the random check.
- New LLM helper with a pluggable provider (the Claude API for now; set `ANTHROPIC_API_KEY` in `.env`). The model and its thinking effort are options on the Settings page. Answers are cached by input and prompt version.

- Review of the first result: themes can no longer be broad words. The Settings block "Content discoverer" has a list of **Broad themes** (never used: the model is told, and a match in its answer is dropped) and a **YouTube footer** field (the text file stays the fallback). The footer is shown under the description on the review page.
- Fewer, truer themes: the prompt asks for as many as the content needs (usually 2 or 3), each a topic the description also covers, in correct English word order ("Humble Inquiry", never "Preaching Art"). The title and description follow where most of the recording's time goes (a discussion with the listeners counts).
- The description starts with the recording's type, verse, date and place in natural language, from the file's own data; a description without the place or year is sent to review.
- Names are spelled as in the Sanskrit glossary ("Caitanya", not "Chaitanya"): the glossary's spellings are given to the model and its answer is corrected afterwards.
- The run shows what it cost (tokens and dollars; the prices are Settings options). Prompt version `content-2`: earlier cached answers are not reused.
- The file page shows the vedabase.io link of the verse once the Class discoverer has run.

### Class discoverer
- Removed the experimental "Improve the chanted verse" option (a second transcription pass on the chanted verse); the test on real recordings was mixed.
- Other-language words for chapter and text can be added in the Advanced block of the Settings page, so a verse announced in Dutch, Spanish and so on can be read when the numbers are spoken as digits or English words. Accented letters in the transcript are no longer split.

### Media manager
- Scanning and importing reads the fingerprints of new files several at a time, so a folder on the NAS is registered about 5 times faster (measured with 0.2 s per file read).
- Reset keeps the values set on the Settings page; only the Baserow writes switch is turned off again.

### Renamer
- The earliest year read as a date (1990) is an option in the Advanced block of the Settings page.
- Acronyms of other speakers and the words dropped from names are options in a new Advanced block on the Settings page.
- The class discoverer reads Whisper language codes from the `whisper_code` column of Baserow `language_terms` (built-in list only as a fallback while the column is empty).
- The recorder file name prefixes (ZOOM, DSC, TASCAM, ...) and the recorder album tags that are ignored are now options on the Settings page (Renamer block), not code.
- Summercamp now comes from a row in `category_terms_folder` (add the row and its spellings in Baserow), not from a pattern in the code. A recorder file in a Summercamp folder is named `..._Summercamp_...` and is no longer flagged.

### Renamer
- Faster on big folders: the names of the other files in a folder are parsed once per folder instead of once per file (a 400-file folder: 46 ms to 4 ms per file). Small clean-ups of two unused helper functions.

### Kirtan splitter
- A kirtan split off a class is now always named `Jaya-radha-madhava` (it was `Jaya-Jaya-Sri-Caitanya` before a CC class). A recording that is singing throughout stays `Kirtan`.

### Class discoverer
- A recording in which no verse is heard now goes to review when the file's only WHAT or category is a general one (`Class`, `Various`, `Unknown`), instead of being marked Done.

### Media manager
- Settings page: the non-secret options that were only in `.env` are now set there, with autosave: Class discoverer (glossary fix and prompt, word timestamps, chunk length and timeout, Whisper languages, delay between vedabase.io requests), Kirtan splitter (early stop, analysis in separate processes), Review (random check rate) and General (operator name, worker counts; the workers apply after a restart). The `.env` value is the starting value. `START_THRESHOLD` is removed (nothing read it).

### Renamer
- Which categories are kirtans now comes from the new `type` column of `category_terms_folder` (`class` or `kirtan`), not from a list in the code. This applies to the Bhajans-over-event rule, the Kirtan folder for kirtan recordings, the mantra choices on the splitter review and the dropped "with <kirtan>" phrase.

### Kirtan splitter
- Clear statuses: a file the splitter handled shows `Splitter: Class` (no kirtan before the class), `Splitter: Kirtan` (singing throughout) or `Splitter: Done`, all green, instead of `Skipped` or `Kirtan splitter Done`. When a reviewer chooses *Do not split* on a recording that the splitter wanted to split, the status is `Splitter: Not split`. Existing files are converted by a database migration.
- A kirtan recording (singing throughout) is now filed in the Kirtan folder. A name such as `Radhastami-Bhajanas` gave the category Radhastami, but only classes go in the Radhastami and Nrsimha-caturdasi folders. The splitter marks the recording and queues the Renamer, which moves the copy and sets the category Kirtan (the file keeps its splitter status). A WHAT that is itself a kirtan category (`Nrsimha-pranama`, `Jaya-radha-madhava`) keeps its own folder.

### Renamer
- Bhajans are always Kirtan: `Radhastami-Bhajanas` is filed under Kirtan, not Radhastami (unless it is a combination: a verse first, or `with`/`and`/`plus` before the word).

### Media manager
- The statuses `Queued <Tool>` and `Processing <Tool>` are merged into `Queued` and `Processing`; the tool is shown in the file list's job column.

## [1.1.0] - 2026-11-22

### Kirtan splitter
- After a split, the class loses a "with Radha Madhava" phrase in its name (`SB-1-19-31-with-radha-madhava` becomes `SB-1-19-31`), because it is no longer a combination recording. The Renamer is queued with the cleaned WHAT.

### Class discoverer
- New Settings option "Improve the chanted verse" (off by default): after the verse is confirmed, the chanting is transcribed a second time with the verse's transliteration from vedabase.io as Whisper's prompt.

### Media manager
- The Run and Preview buttons now have short tooltips ("Process file(s)" and "Preview mode. No files are changed") instead of the long explanation.
- Live progress: a running job shows what it is doing. The file list has a spinner (a clock while queued) next to the status with the step in a few words and the percent ("Transcribing 3/14 21%", "Loudness 2%"), updating live; the Jobs page shows the step and a progress bar; the file page names the step. Reported by the Class discoverer and the Kirtan splitter. The progress bar uses the Material 3 primary color in light and dark.
- A banner asks for a restart when the program files changed after the portal started (a `git pull` while it ran made jobs fail with an import error).
- Running the Renamer again on a file it has already confirmed no longer stops a pipeline run: the next tool is queued.

### Renamer
- A country code that contradicts a place Baserow knows with one country (`Oslo_fi`) is corrected to the place's country (`Oslo-no`) without a review, and noted in the Baserow `notes`.

### Class-discoverer
- The chanted Sanskrit now confirms a verse too: it is compared with the verse's transliteration on vedabase.io by its consonants, so Whisper's by-ear spelling still matches (Oslo: 92% for the right verse, 20% for the wrong one). The review shows "Sanskrit heard".
- Settings page, block "Class discoverer": "Only transcribe speech" (off by default). Parts without speech are not given to Whisper and text written over non-speech is dropped, which removes most invented text and saves time.
- Sanskrit glossary: known Whisper misspellings of Sanskrit names and terms (`Harry Krishna`, `Bhagwad Geeta`) are replaced by the glossary's spelling in the transcript. Optionally the terms are given to Whisper as its prompt (`TRANSCRIBE_GLOSSARY_PROMPT`, off).
- Transcripts are written as `.srt` (SubRip) instead of Markdown. A transcript already written as `.md` still follows its audio.
- When the announced verse differs from the filename's, and only the filename's verse is heard on vedabase.io, the filename is kept without a review. The review says how much of each translation was heard and marks an unconfirmed verse on its button.
- A spoken correction up to 20 seconds after the announcement is read ("chapter 9 ... no, chapter 19").
- The log has a line for each vedabase.io page fetched and one for each verse check.
- Transcription: a stretch of 20 to 90 s without text in the first 15 minutes (Whisper skipped it as "no speech", so the read translation of the verse was missing) is decoded again with the no-speech check off.
- The verse announcement is read when Whisper writes "3rd Kanto" or "Kanchu", and when the speaker corrects a number ("chapter 9, no, chapter 19"): the later number wins and the earlier reading is tried on vedabase.io if the later one is not confirmed.
- Transcription is now chunked and watched: a stalled chunk is stopped and retried (temperature fallback, then whisper.cpp), repetition loops are collapsed, each chunk is logged, and a transcript full of repeated or invented lines sends "no verse heard" to review instead of Done. New settings `TRANSCRIBE_CHUNK_S` and `TRANSCRIBE_CHUNK_TIMEOUT_S`.
- A transcript now follows its audio: when the Renamer renames the copy or files it in another category folder (also after a Save in the portal), the transcript moves and is renamed with it.
- Transcripts are saved in the matching category subfolder of `transcriptions/`, the same folder the audio copy has in processed-files.
- A verse only counts as the class verse when it is announced in the first 10 minutes and before the Translation or Purport is read, so a verse quoted in the purport can no longer win.

### Media manager
- Settings page: the "File list" block is now called **Filters** and has a new option **Default Show** (50, 100, 200 or 500). The file list's Show selector starts on it and Reset all returns to it. It saves by itself.
- Settings page, Reset block: new checkbox **Also delete all earlier database backups** (also `uv run mam reset --old-backups`). It removes the older `mam-export-*` folders in `~/.mam/backups`; the backup made by that reset is always kept. Off by default.
- Settings, Reset: with "Delete the processed copies" the reset also removes the transcript files in `transcriptions/` (the page shows how many). Cached transcripts in the database stay unless "Also clear caches" is ticked, so a re-run does not transcribe again.
- Jobs page: a Scan folder result now has collapsible lists. **Identical copies** are grouped by folder and show which registered file each one duplicates; **other files ignored** are grouped by file type with counts. The lists keep the first 2000 of each (the counts stay complete).
- Settings page: options now save by themselves when you change them (a check mark shows, or the problem if a value is refused), so there are no Save buttons any more.

### Renamer
- Language words (`GER`, `deutsch`, `nederlands`...) and country words (`Holland`, `UAE`, `Cesko`...) now come from the new Baserow tables `language_terms` and `country_terms`, and the places that are no real location or have no country from the `not_place` and `no_country` checkboxes of `place_country`. The built-in lists are gone. Add `BASEROW_LANGUAGE_TERMS_TABLE_ID` and `BASEROW_COUNTRY_TERMS_TABLE_ID` to `.env` (see `.env.example`).
- Place spellings (`Praha`, `Koln`, `Rdesh`, `NYC`...) now come from the `Aliases` column of `place_country`, and the class words dropped next to a verse (`SB 3.1.20 class`) from the terms of the `Class` category. The built-in lists are gone, and so is the one-off place data of `mam place-country sync`.
- New **Class** category (from the `category_terms_folder` table): a file in a `Lekce`, `Lecture`, `Class` or `Lezing` folder with no other clue is named `..._KKS_Class.mp3` and filed in the `class` folder, until the class-discoverer finds the real type.
- Category words now come only from the `category_terms_folder` table (the built-in word list in `aliases.yaml` is gone).
- A file whose name gives no WHAT (`R09_0008.MP3`, `ZOOM0001.MP3`) now takes it from the category of its parent folder: files in `vyasa puja 2015` become `2015-MM-DD_KKS_Vyasa-puja.mp3` (then `-2`, `-3` for files with the same name). Not used for the scripture categories (SB, BG, CC), which need a verse.
- New **Renamer** block on the Settings page with two options, for processing the archive automatically:
  - **Move files instead of copying** (off by default): the file is moved to processed-files and no longer stays in the archive. A move across disks (the NAS to this computer) is copied, read back and compared before the original is removed; if anything fails the original stays, and nothing is overwritten. Reject and Exclude put a moved file back where it came from; the Settings Reset will not delete processed copies that are the only copy.
  - **Add postfix to processed filenames** (empty by default, for example `_processed`): after a copy, the original left behind is renamed with the postfix (`2008-01-04_processed.mp3`) so processed files are easy to see. The new copy keeps its clean name; the postfix is not used when moving. Reject gives the original its name back.
- Byte-identical copies of a file (found by a scan) now go to their own folder `identical-files/` (next to `processed-files/`, not inside it) when the Renamer runs on the file they duplicate: copied, or moved when *Move files instead of copying* is on. They keep their own name (`-2`, `-3` on a clash), are handled once, and Reject/Exclude put moved copies back. Files without a WHAT now go to `unprocessed-files/`, also next to `processed-files/` (was `processed-files/_unresolved/`; copies already there are not moved automatically). New `.env` settings `MEDIA_UNPROCESSED_FILES_PATH` and `MEDIA_IDENTICAL_FILES_PATH`; Reset, Delete and `mam doctor` cover all three folders.
- `unprocessed-files/` and `identical-files/` keep the folders the original sat in, below its import root (`2012/Radhadesh Jan 2012/`), because the folder names are clues for sorting the files later.

### Class discoverer
- The result now says where the time went: `Took 4 min 12 s (volume 3 s, transcription 3 min 58 s, verse check 11 s)`, also stored per step in the job result. First measure on the Mac: a 100 minute recording takes about 3 minutes (about 31 times real time).
- New tool: evens out the volume of the class (-18 LUFS, only when needed), transcribes it (mlx-whisper on Apple Silicon, whisper.cpp elsewhere; the transcript is cached and written to `transcriptions/`), finds the verse the speaker announces and confirms it on vedabase.io (verse pages cached for good, 10 s between requests). In the Action menu and as `mam class-discover <file>`.
- A confirmed verse that the filename lacks is given to the Renamer at once (and to the video's row when the class came from a video); a different verse than the filename's goes to review with both candidates and an excerpt; so do unconfirmed verses and files with no verse and no category. 5% spot checks. Detected languages go to the `language` field. No title (the content-discoverer adds it) and no trimming.
- `uv sync` now installs mlx-whisper on Apple Silicon Macs (it brings torch, a large download). New optional `.env` settings: `TRANSCRIBER_BACKEND`, `WHISPER_MLX_MODEL`, `WHISPER_CLI`, `WHISPER_CPP_MODEL`, `WHISPER_DEVICE`, `TRANSCRIBE_WORDS`, `VEDABASE_URL`, `VEDABASE_DELAY_S`. The unused `vedabase_verse` table (migration 0004) stays empty: verse pages are cached in `vedabase_cache`.

### Kirtan splitter
- Fix: a recording with no kirtan (speech from the start) now continues to the class discoverer in the pipeline instead of stopping.
- New tool: finds where the kirtan ends in a recording that is kirtan followed by a class, from the audio alone (a local voice-activity model for the speech, loudness and treble for where the music stops, and silences; no transcription), and splits it into a kirtan file (named by mantra type) and the class. Runs after the Renamer; in the Action menu and as `mam kirtan-split <file>` (dry run by default, prints a timeline).
- Music throughout or no kirtan: not split. Unsure cuts open a review with a page to edit the time; sure ones (the music clearly stops, then speech; a kirtan of 1.5 to 35 minutes) are cut automatically, with 5% spot checks. The score is shown but no longer decides.
- A long kirtan followed by less than 3 minutes of talk (closing words) is a kirtan recording and is not split.
- Faster: the audio is decoded once instead of three times (about 30% less time per file, same results), and several files are analysed at the same time on the CPU pool (up to 8 workers, one per core minus 2).
- Class recordings finish sooner: the analysis stops once the class has lasted 5.5 minutes after the kirtan, because nothing later can change the cut. The decision looks at the first 5 minutes of the class only. Recordings that are not clear-cut are still analysed in full.
- Waveform editor on the review page: the kirtan and the class as two colored regions; drag the edge between them, nudge it by 0.1 or 1 s, cut at the playhead or type the time, and listen 3 s before, around or after the cut. A long recording opens after a one-time preparation (peaks and, for WMA and video, a small mp3 preview, kept in the work folder).
- Fix: a class that opens with a sung mantra is no longer cut 40 to 55 minutes in. The kirtan before a class must be a stretch of at least 90 s that is mostly music (70%), not music seconds scattered through a long class. A short sung opening (up to 90 s) belongs to the class. A recording of bhajans that begins with an announcement, or has talks in between with music after them, is a kirtan recording. The review reasons now say what was found at the start.
- Times are written as `hh:mm:ss.mmm` everywhere (review reasons, the cut field, the waveform header), never as plain seconds. The waveform shows the time under the mouse.
- A random check (5% of the sure decisions, `SPOT_CHECK_RATE`) now says so in plain words: nothing is wrong, nothing was changed.
- A recording of bhajans with talks in between and 10 minutes or more of music after the last talk is a kirtan recording, skipped without a review; with 5 to 10 minutes it is proposed and checked.
- Video recordings: the audio is extracted as mp3 first.
- Common phrases are ignored for now (they need a transcript).

### Media manager
- New **Delete**: "Delete (to the Trash)" in the Files Action menu (selected or all matching files, with a confirmation) and a **Delete** button on the file details page. The copy in processed-files is moved to the Trash (macOS Trash, Windows Recycle Bin), so it can be put back by hand. The original on the NAS and the Baserow row are never touched. The file stays in the list with the status `Deleted` and is not processed again; an open review on it is closed.
- **Exclude** now cleans up: the original stays where it was imported, and a copy the Renamer already made in processed-files is moved to the Trash (the button warns first). The file stays in the list as `Excluded` and is not processed again.
- Details page tidied up: the waveform is always shown above the form (it replaces the old "Listen" player and is the same player as the Kirtan splitter's, which adds the cut when a review is open); the form is set apart in its own highlighted block; input fields now stand out from their card in dark mode; the Renamer proposal, derived files, jobs and history are in one collapsed section under the page. The splitter evidence shows its times as `hh:mm:ss.mmm`.
- Material Design 3 in light mode too, on every page: M3 colors, pill-shaped buttons, rounded cards, filled input fields, M3 colors for the waveform.
- Icons instead of words where the meaning is clear (preview, run, next review, waveform play/nudge/zoom controls, upload, cancel queued, reset filters), each with a tooltip. The "Preparing the waveform" sentence and the "Loading…" text are now just a spinning icon.
- Dark mode follows Material Design 3 (baseline dark colors: surfaces, text, outlines, primary and error colors) with higher contrast. Placeholder text is readable, and the form card header is a neutral surface instead of dark blue. Explanations of buttons and fields are tooltips (a (?) icon next to the label, or hover on the button) instead of text on the page; light mode is unchanged.
- Approving a review in a pipeline run now says that the pipeline goes on ("The pipeline continues by itself: Kirtan splitter is queued for this file"), with the spinner until the job has finished.
- The file page and the Renamer review page are one page, `/details/<id>`: a file with a pending review shows the reasons and Approve / Reject / Exclude, other files show Save (so a finished file can still be corrected and updated in Baserow). Old `/files/<id>` and `/review/<id>` links redirect. The Kirtan splitter review is on that page too; saving the name there no longer closes it.
- New "Do not create row" choice under "Baserow media row": saves or approves without writing to Baserow. Preselected while "Baserow writes" is off.

### Project
- Versioning and this changelog started.

## [1.0.0] - 2026-11-01

First approved release: the helpers, the media manager and the Renamer.

### Media manager
- Web portal (`uv run mam serve`) with file list, filters, file page, reviews, jobs and settings.
- Job queue with live updates, Baserow switch (live or dry run), reset with automatic backup.
- Place and country lists from Baserow, with `place_country` aliases.

### Renamer
- Finds date, WHAT and WHERE from filename, folders, tags, sibling files, the Baserow media table and
  the travel schedule; copies to processed-files and opens reviews when unsure.
- Hand-written aliases beat real places; `Summercamp` gives the Summercamp category.

### Helpers
- Baserow, file organizer, local database and audio optimizer.
