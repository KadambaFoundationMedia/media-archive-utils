# Class Discoverer Tool

## Table of contents
- Introduction
- Goals
- Requirements
- Evidence and confidence
- Example file

## Introduction
This tool will try to determine, or confirm, the type of class or the scripture/verse that is being discussed in the recording. The filename, the transcription and other metadata should provide evidence. And the evidence is compared, and possible enriched, by comparing it to the vedabase (https://vedabase.io) which is the authoritative source of vaisnava scriptures. The type of class/scripture/verse determines the "WHAT" part of the filename convention. When the filename already provides the "WHAT" information this is used by this tool to confirm it. When the filename does not provide enough evidence this tool will try to determine which type of scripture is discussed in the recording. When the "WHAT" is discovered, the filename is enriched with this new information. Last but not least the transcription will be analysed and a fitting title will be generated from the class.

All recordings are from ISKCON temples, (the International Society for Krishna consciousness, also known as the “Hare Krishna movement) and other venues. During a class the speaker discusses certain parts of the Vaisnava literature like the Srimad bhagavatam, Bhagavad-gita and Caitanya-caritamrta. All the scriptures are available on https://vedabase.io and this is the authoratative source on the teachings of A. C. Bhaktivedanta Swami Prabhupada. 

## Goals
- Use @helpers/audio-optimizer/SPECS.md to improve the audio quality of the whole recording
- Transcribe the full recording
- Save the transcription to a new file in the default transcription folder, in the matching category subfolder (same principle as the Renamer tool uses)
  - Use the tools/renamer/specs.md tool to rename it correctly
- Determine the scripture and verse from the filename, transcription or other metadata
  - Use the https://vedabase.io to confirm or enrich the "WHAT"
- Use tools/renamer/specs.md tool to rename the recording when new metadata is found

## Requirements
- Transcribe the full recording using a local whisper model that is optimised for MacOS (MLX)
  - Always use Whisper Large Turbo, latest version, optmised for MacOS (MLX) or similar models. The goal is to transcribe the class as fast and accurate as possible, but we dont want to sacrife transcribing speed compared to 100% quality.  
  - On Windows use whisper.cpp `whisper-cli` with the GGML large-v3-turbo model (see @ARCHITECTURE.md)
  - Reuse the shared transcript when the kirtan-splitter already transcribed this content (cached by content hash)
- The audio-optimizer is only used here for the whole-recording gain. Audience-question gain is done by the class-trimmer.
- The announcement is also read when the chapter or canto is a digit ordinal ("the 14th chapter, ... text 22 to 25"). The first verse of an announced range must exist on vedabase.io; the last may have no page of its own, because texts explained together share one (BG 14.22-25). A filename with the first verse of an announced range is the same verse and stays as it is (decided 2026-12-05)
- When the transcript shows a different verse than the filename: a confirmed announced verse corrects a filename verse that is not heard; otherwise keep the filename and flag the file for review (see @SPEC.md)
- Use common phrases to determine timestamps @docs/references/recording-common-phrases.md
- See @docs/references/verse-structure.md for the default verse structure
- See @docs/references/editing-standard.md for insights into the recording and editing standards
- Use @docs/references/sanskrit-glossary.json for sanskrit terms and matching words during transcription
- Chanted verses and prayers are heard with a Sanskrit speech model, and the lines of a confirmed verse and of known prayers are written in the transcript (helpers/sanskrit-asr/SPECS.md, see @SPEC.md section 4, decided 2026-12-05)
- Never present a guess as what was said: words Whisper was not sure of are written as `[unclear]` in the transcript file (see @SPEC.md section 5, decided 2026-12-01)

## Evidence and confidence
- The filename takes precedence over other evidence, except when the speaker announces another verse that vedabase.io confirms and the filename's verse is not heard (decided 2026-12-05, see @SPEC.md section 4)
- The transcription can help confirm or enrich evidence and increase confidence

## Example file
File: trimming-samples/2008-01-04-2.mp3
Class start timestamp: 29:19:989
Common phrase: "Bhagavad-gita as it is, chapter"
Notes: The filename "2008-01-04-2.mp3" does not provide evidence about the class or scripture/verse. From the transcription it can be determined that this is a class on "Bhagavad-gita, 2nd chapter, text 51".
Process: The filename should be renamed to "2008-01-04_KKS_BG-2-51.mp3" by the renamer tool. The Renamer tool will also update the media table.
Warning: The gain level of the speaking part is very low and this will impact the transcription quality. So it is always advised to call the helpers/audio-optimizer/ to improve the audibility before transcribing!
