# Sanskrit speech helper

Decided 2026-12-05 (Edwin asked for better Sanskrit transcription). Whisper writes chanted Sanskrit badly, loops on it or skips it, also when told the language is Hindi (the first try, replaced by this).

## The model
- **Su-śrotā** (`prathoshap/sushrota-sanskrit-asr`): AI4Bharat's IndicConformer CTC model fine-tuned on Sanskrit recitation. Used in its int8 ONNX form (`harikrishnad1997/sushrota-sa-ctc-onnx`, MIT, an unofficial conversion), run with onnxruntime on macOS and Windows.
- About 138 MB (`sa_ctc.int8.onnx`, `frontend.json`, `tokens.json`), pinned to one revision and checked by size and SHA-256. Downloaded on first use or with `uv run mam sanskrit-model` into `~/.mam/models/sushrota-sa/`; offline afterwards. `mam doctor` reports it.
- It writes Devanagari with a time per symbol. The front end (80-band log-mel) is computed with numpy.

## What it is used for (class discoverer, `chant.py`)
- **Listening:** the whole recording cut at the speaker's pauses, and the 200 s after the verse announcement once more in 6 s windows every 2 s. What was heard is kept in the work folder (`class-discoverer/sanskrit/`), so a re-run listens once. `CLASS_SANSKRIT_LISTEN=false` turns it off.
- **Nothing the model hears is written itself.** It is compared with known texts, consonant by consonant (edit distance): the verse's lines on vedabase.io and the prayers in `docs/references/sanskrit-prayers.json`.
- **Confirming a verse:** the share of its lines (weighed by length) heard within one minute, near the announcement (60 s before to 10 minutes after; the first 15 minutes without one). From 0.80 (`CHANT_CONFIRM`) the verse is confirmed.
- **Writing:** a line is written where it is heard when another line of the same verse or prayer is heard close by, when a long line is heard almost perfectly, or when a one-line mantra is heard well. It replaces what Whisper made of that moment. Verse lines only for a confirmed verse; prayers always.

## Limits
- Only known texts are corrected. Sanskrit quoted from other verses during the purport stays as Whisper wrote it. To have another prayer written, add it to `sanskrit-prayers.json`.
- A verse repeated by a group, or chanted unclearly, may be heard only in part; those lines stay as they were.
- A written line has the vedabase.io spelling, also when the speaker stumbled over it.
