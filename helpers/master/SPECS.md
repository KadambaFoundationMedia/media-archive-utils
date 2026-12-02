# Master helper

Code: `mam/helpers/master.py`. Rules: SPEC.md section 2 ("WAV masters").

- `find_companion`: the same recording in the other format. Same folder, and either the same base name or the same first two name parts (`150905_0124_initiation.wav` / `150905_0124_D_initiation.mp3`), and a duration within 2 s (required for the looser name match).
- `encode_mp3`: the WAV to a CBR 320 kbps MP3, atomically (`.part` file, then rename).
- `place_master`: copies the original WAV next to the MP3 as `<mp3 base name>.wav` (always a copy; the postfix marks the original).
- `follow_rename`: the master takes the MP3's name when the MP3 is renamed.
- `cut_like`: cuts the master by stream copy with the times used for the MP3 (splitter, trimmer).
- `trash_master`: removes the master with the MP3 (Reject, Exclude, Delete); only below processed-files.
- The link is `meta["master"]` (`path`, `generated`) on the MP3's record.
