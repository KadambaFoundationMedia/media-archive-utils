# MP3 maker

Decided by Edwin on 2026-12-02. Code: `mam/tools/mp3_maker/tool.py`; helper: `helpers/master/SPECS.md` (`mam/helpers/master.py`). In the Action menu and as `mam mp3-make <file>` (dry run by default). The authoritative rules are in SPEC.md section 2 ("WAV masters") and section 4 (pipeline order).

## Purpose
A recording that has a WAV keeps the WAV as its **master**; the **MP3 is the distributed file**. The Renamer only renames (it must stay fast), so a recording that exists only as a WAV is renamed as a WAV. This tool then makes its MP3.

## Where it runs
A pipeline step right after the Renamer (`renamer → mp3-maker → kirtan-splitter → ...`), on the CPU pool. It does not change a file's status.

## What it does
- Input: the renamed WAV in processed-files.
- The WAV stays as the master. The MP3 is written next to it, same base name, **CBR 320 kbps**, the WAV's sample rate (48 kHz when MP3 cannot hold it), at most two channels, no tags yet.
- The MP3 becomes the recording: `processed_path`, name and hash change; the WAV is kept in the record as `meta["master"]` (`generated: true`).
- It queues the Renamer once (status kept) to tag the MP3 and write `audio_file_location` and `audio_wav_location` to the Baserow row (following the Baserow writes switch).
- An MP3 whose length differs from the WAV by more than 2 s is removed and the job fails.

## Passes straight through (no MP3 needed)
Not audio; not a WAV; a WAV that is already the master of an MP3 (`master_of`); a recording that already has a master. The pipeline then goes on.

## Dry run
Says what would be kept and made; writes nothing.
