# Media Archive Tools

## Project overview
Local tools for renaming and processing media files (audio/video) stored on a NAS, coordinated by a webbased media manager where single files or batches are sent to one or more tools. Most of the processing runs locally; some processing requires cloud services. The archive consist of audio, music, video, text, design files and ebooks. The focus is on audio and video files and they make up for the bulk of the archive. There are approximately 15TB of files that are located on a local NAS. The files are recordings of Kadamba Kanana Swami, an ISKCON guru, who travelled the world to various ISKCON centers. There he was recorded during the morning and evening programs (called classes) and during festivals and events. The recordings can be kirtans (mostly singing), classes, a combination of both, and sometimes workshops, seminars or event/festival addresses. Most of the recordings were added “as-is” without proper naming or editing but there is some folder structure.

The goal is to build those tools and the media manager to discover and properly rename those files, categorise them and edit the recordings to our standards. These tools must be able to run locally in a MacOS or Windows environment and must be portable. The tools are coordinated by the media manager where the tooling can be executed to process files and folders in batches. Secondly any recordings that are flagged can be reviewed, edited and approved or rejected using the media manager.

## Key documents
- Project specification (cross-cutting decisions, authoritative): @SPEC.md
- Architecture: @ARCHITECTURE.md
- Tool contract (jobs, results, errors): @CONTRACTS.md
- Tool specs live in each tool's folder (tools/<name>/SPECS.md); read the relevant one before working on a tool.
- Helper specs live in each helpers's folder (helpers/<name>/SPECS.md); read the relevant one before working on a helper.
- Reference files live in docs/references/: read the revelant one before working on a tool/helper

## Reference documents
- Filenaming convention: @docs/references/filenaming-convention.md
- Verse structure: @docs/references/verse-structure.md
- Editing standards: @docs/references/editing-standard.md
- Common phrases: @docs/references/recording-common-phrases.md
- ID3 tags: @docs/references/idv3-tags.md
- Sanskrit prayers: docs/references/sanskrit-prayers.json
- Vaisnava calendar export for Amsterdam: @docs/references/vaisnava-calendar-amsterdam-export.ics

## Helpers
- Baserow Helper (helpers/baserow/SPECS.md): This connects to Baserow and provides CRUD actions.
- File organizer (helpers/file-organizer/SPECS.md): This moves media files to their final location
- Speaker profile helper (helpers/speaker-profile/SPECS.md): tells the speaker's voice from the audience
- Sanskrit speech helper (helpers/sanskrit-asr/SPECS.md): hears chanted verses and prayers
- Local DB helper (helpers/local-db/SPECS.md): This keeps track of the status of each file that is processed
- Master helper (helpers/master/SPECS.md): WAV masters next to their MP3 (pairing, MP3 encoding, following renames and cuts)
- Vaisnava Calender Helper (helpers/vaisnava-calendar/SPECS.md): Matching recording dates to vaisnava calendar dates for enriching the title and media catergory

## Tools
- Media Manager (tools/media-manager/): Webbased media manager for processing and reviewing media files
- Renamer (tools/renamer/): Find and rename files using our filename convention
- MP3 maker (tools/mp3-maker/): Make the distributable MP3 of a recording that only exists as a WAV; the WAV stays as the master
- Kirtan Splitter (tools/kirtan-splitter/): Review audio and split the file when a combination file is found.
- Class discoverer (tools/class-discoverer/): Transcribe and analyse the type of class in the recording and compare it to the vedabase.io
- Content discoverer (tools/content-discoverer/): Generate a summary and relevant themes from the recording for Youtube
- Class trimmer (tools/class-trimmer/): Class trimmer Tool(docs/):  This will trim the class to our editing standard

## Repository layout
- mam/                  Python package with all code (`mam` CLI, config, logging)
- mam/helpers/<name>/   helper code (underscored names, e.g. mam/helpers/local_db/)
- mam/manager/          media manager: FastAPI app, job queue, templates
- mam/tools/<name>/     tool code (e.g. mam/tools/renamer/; the MP3 maker is mam/tools/mp3_maker/)
- tests/                pytest suite; tests/fixtures/golden.yaml holds the spec examples
- tools/media-manager/  webbased file reviewer (specs)
- tools/<name>/         one folder per tool (SPECS.md, CLAUDE.md)
- helpers/<name>/       one folder per helper (SPECS.md, CLAUDE.md)
- docs/                 shared documentation
- docs/references       shared documentation for specific tools
- transcriptions/       folder where transcriptions are stored
- sample-files/         sample media files to be processed
- processed-files/<sublfolder>/      processed media files organised in subfolders
- unprocessed-files/    renamed copies without a WHAT (sibling of processed-files)
- identical-files/      byte-identical copies of files, copied or moved by the Renamer
- trimming-samples/     sample files for the tools/kirtan-splitter/ and tools/class-discoverer/ tools

## Tech stack
- Language/framework: Python (uv), FastAPI, Jinja2 + Bootstrap 5 + HTMX + Alpine.js, wavesurfer.js
- Database: SQLite on the local machine, never on the NAS share
- Audio/video processing: ffmpeg/ffprobe; transcription with mlx-whisper (macOS) or whisper.cpp (Windows)
- LLM: pluggable provider, Claude API by default

## Commands
- Install: `uv sync`
- Run media manager: `uv run mam serve` (http://127.0.0.1:8000)
- Run the MP3 maker from the command line: `uv run mam mp3-make <file>` (dry run; add `--no-dry-run` on the renamed WAV copy)
- Run the Kirtan Splitter from the command line: `uv run mam kirtan-split <file>` (dry run; add `--no-dry-run` after the Renamer has run)
- Run the Class discoverer from the command line: `uv run mam class-discover <file>` (dry run; add `--no-dry-run` on the renamed copy)
- Run the Content discoverer from the command line: `uv run mam content-discover <file>` (dry run; needs the class discoverer's transcript and `ANTHROPIC_API_KEY`; add `--no-dry-run` on the renamed copy)
- Run the Class trimmer from the command line: `uv run mam class-trim <file>` (dry run; needs the class discoverer's transcript; add `--no-dry-run` on the renamed copy)
- Run the Renamer from the command line: `uv run mam rename <file-or-folder>` (dry run; add `--no-dry-run` to copy)
- Environment check: `mam doctor`
- Show version: `uv run mam --version` (also in the portal footer)
- Run tests: `uv run pytest` (add `-m slow` for transcription integration tests)
- Lint/format: `uv run ruff check .` and `uv run ruff format .`

## Rules (always follow)
- Never overwrite or delete original media files; write new files or use staging. The only exception is the Renamer's two Settings options (move instead of copy; postfix on the original), both off by default (SPEC.md section 2).
- Every tool/helper that changes files must support a dry-run mode.
- Never run tools/hlpers against the real NAS during development; use test fixtures in /sample-files/].
- Every rename or file change is recorded in the local database and in the media table (baserow)
- If a spec is unclear or marked undecided, ask instead of guessing.

## Conventions
- Versioning: one project version in `mam/__init__.py` (semver). Every change users notice adds a line under `[Unreleased]` in CHANGELOG.md in the same commit; a release moves those lines under a new version heading and bumps `__version__`.
- Python 3.12, ruff (line length 100), type hints everywhere.
- Settings only through `mam.config.get_settings()`; never read `.env` directly.
- File-changing functions take `dry_run` (default True) and record a `file_event` in the local DB.
- Never write below an originals folder: call `assert_writable()` before any write.
- Baserow writes go through `BaserowClient` (validation, merge policy, write log for undo).
- Expected failures raise subclasses of `mam.errors.MamError`.
- Logging via `logging.getLogger(__name__)`; console is readable, `~/.mam/logs/mam.log` is JSON lines.
- Schema changes need an Alembic migration in mam/helpers/local_db/migrations/versions/.

## Open decisions
- See "Open decisions" in @SPEC.md