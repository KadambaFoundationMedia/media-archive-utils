"""Typed settings loaded from .env (see .env.example)."""

from __future__ import annotations

import getpass
import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOME = Path.home() / ".mam"


FOLDER_FIELDS = (
    "media_sample_files_path",
    "media_processed_files_path",
    "media_unprocessed_files_path",
    "media_identical_files_path",
    "inbox_path",
    "trimming_samples_path",
    "transcriptions_path",
    "local_db_path",
    "work_dir",
    "models_dir",
    "log_dir",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Baserow
    baserow_api_url: str = "https://api.baserow.io"
    baserow_api_token: str = ""
    baserow_database_id: int | None = None
    baserow_media_table_id: int | None = None
    baserow_travel_schedule_table_id: int | None = None
    baserow_category_terms_table_id: int | None = None
    baserow_place_country_table_id: int | None = None
    baserow_language_terms_table_id: int | None = None
    baserow_country_terms_table_id: int | None = None

    # Folders
    media_sample_files_path: Path = REPO_ROOT / "sample-files"
    media_processed_files_path: Path = REPO_ROOT / "processed-files"
    # Files without a WHAT wait here (not in processed-files), and byte-identical copies of a
    # file are collected in their own folder. Three sibling folders, no nesting.
    media_unprocessed_files_path: Path = REPO_ROOT / "unprocessed-files"
    media_identical_files_path: Path = REPO_ROOT / "identical-files"
    # Root of the mounted NAS archive. Originals under this path are never written to.
    nas_root: Path | None = None
    # Folder for uploads and the watched inbox (treated as originals).
    inbox_path: Path = DEFAULT_HOME / "inbox"
    trimming_samples_path: Path = REPO_ROOT / "trimming-samples"
    transcriptions_path: Path = REPO_ROOT / "transcriptions"

    # Transcription (SPEC.md section 1): `auto` is mlx-whisper on Apple Silicon, else whisper.cpp.
    transcriber_backend: str = "auto"  # auto | mlx | whispercpp
    whisper_mlx_model: str = "mlx-community/whisper-large-v3-turbo"
    whisper_cli: str | None = None  # path of whisper-cli when it is not on PATH
    whisper_cpp_model: Path | None = None  # ggml-large-v3-turbo.bin
    whisper_device: str = "auto"  # auto: Metal/GPU first, local CPU when that fails
    transcribe_chunk_s: int = 300  # the recording is transcribed in chunks of about this length
    transcribe_chunk_timeout_s: int = 240  # a chunk taking longer is stopped and retried
    # Languages the recordings are in. Whisper detects the language from the first 30 s of a
    # chunk; kirtan makes it hear Turkish or Hebrew. A chunk detected as another language is
    # decoded again in English.
    transcribe_languages: str = (
        "en,nl,de,fr,es,pt,it,hi,ru,cs,sk,pl,hr,sr,sl,bg,hu,sv,no,da,fi,lt,lv,et,uk,bn,ta,te"
    )
    sanskrit_glossary_path: Path = REPO_ROOT / "docs" / "references" / "sanskrit-glossary.json"
    transcribe_glossary_fix: bool = True  # known misspellings become the glossary's spelling
    transcribe_glossary_prompt: bool = False  # give Whisper the glossary terms as its prompt
    transcribe_speech_only: bool = False  # only speech goes to Whisper (Settings page option)
    transcribe_words: bool = False  # word timestamps cost speed; segment timestamps suffice
    # words Whisper was less sure of than this show as [unclear]; 0 turns it off
    transcribe_unclear_below: float = 0.4
    # hear chanted verses and prayers with the Sanskrit speech model (class discoverer)
    class_sanskrit_listen: bool = True
    # a recording is marked poor audio when this many 5-minute stretches (after the first 10
    # minutes) have more than this percentage of unclear words
    poor_audio_unclear_percent: float = 5.0
    poor_audio_stretches: int = 2

    # Vedabase (robots.txt asks 10 s; Edwin chose 3 s on 2026-12-05; pages are cached)
    vedabase_url: str = "https://vedabase.io"
    vedabase_delay_s: float = 3.0

    # LLM (SPEC.md section 1): a pluggable provider; the Claude API is the default. Used by the
    # content discoverer. An empty key falls back to the SDK's own credentials (`ant auth login`).
    llm_provider: str = "claude"
    anthropic_api_key: str = ""
    llm_model: str = "claude-sonnet-5-5"
    llm_effort: str = "low"  # low | medium | high: how hard the model thinks (cost and speed)
    llm_timeout_s: float = 300.0
    # Content discoverer: its first N results are reviewed before it works on its own, and
    # the YouTube footer comes from this file ({year} is the current year).
    content_review_first: int = 0
    content_overwrite_baserow: bool = True  # write over themes/description already in Baserow
    # Class trimmer: cut without a review when it is sure (off until it is tuned on real classes)
    class_trim_without_review: bool = False
    # Audience gain: passages in another voice than the speaker's are raised to the speaker's
    # level. A window counts as the speaker from this similarity to the voice profile, as the
    # audience up to the lower one, and as unsure in between.
    class_audience_gain: bool = True
    class_speaker_similarity: float = 0.42
    class_audience_similarity: float = 0.30
    # Vaisnava calendar export (festival and appearance days), used by the Renamer as evidence
    vaisnava_calendar_path: Path = (
        REPO_ROOT / "docs" / "references" / "vaisnava-calendar-amsterdam-export.ics"
    )
    content_footer_path: Path = REPO_ROOT / "docs" / "references" / "youtube-footer.txt"
    # Settings page, block "Content discoverer": a footer typed there wins over the file; themes
    # that are too broad are never used; prices (USD per million tokens) only for the cost shown.
    content_footer: str = ""
    content_broad_themes: str = (
        "Krishna Consciousness, Spiritual Life, Devotion, Devotional Service, Bhakti, "
        "Spirituality, Krishna, God, Philosophy, Religion, Love"
    )
    llm_credit_usd: float = 0.0

    # Local state (never on the NAS share)
    local_db_path: Path = DEFAULT_HOME / "mam.sqlite"
    work_dir: Path = DEFAULT_HOME / "work"
    models_dir: Path = DEFAULT_HOME / "models"  # downloaded models (speaker, Sanskrit speech)
    log_dir: Path = DEFAULT_HOME / "logs"

    # Auto/review decisions (SPEC.md section 10)

    # Renamer: recorder file names (set on the Settings page)
    recorder_prefixes: str = "ZOOM,STE,DSC,MVI,IMG,REC,DR,LS,VN,WS,TASCAM,DM,MOV"
    recorder_albums: str = "tascam,zoom,roland,olympus,sony,dr-"
    renamer_flag_no_what: bool = False  # review a file whose name gives no WHAT
    # Renamer, Advanced: speakers other than KKS (flagged) and words dropped from names
    other_speakers: str = "SNS,BVS,KKD,KVS,BVPS,RNS"
    min_year: int = 1990
    # Class discoverer, Advanced: words that count like chapter / text in other languages
    words_chapter: str = ""
    words_verse: str = ""
    noise_words: str = "hh,his,holiness,mp3,wav,stereo,jet,clean,copy,edited,unedited"

    operator_name: str = Field(default_factory=getpass.getuser)

    # Worker pools
    workers_ml: int = 1
    # ffmpeg and audio analysis (the Kirtan splitter): one per core, keeping two cores free
    workers_cpu: int = Field(default_factory=lambda: max(2, min(8, (os.cpu_count() or 4) - 2)))
    # run the Kirtan splitter's analysis in separate processes (threads stop scaling at about 3)
    analysis_in_processes: bool = True
    # stop analysing a recording once the class is found (the cut cannot change after that)
    analysis_early_stop: bool = True
    # the usual length of a kirtan before a class, in minutes: another length is flagged
    kirtan_min_minutes: int = 3
    kirtan_max_minutes: int = 120
    workers_io: int = 4
    # CPU and copy workers scale between 1 and the numbers above with the machine's load
    autoscale_workers: bool = True
    # the CPU, GPU, memory and temperature bars in the header (off: hidden and not measured)
    show_resources: bool = False

    @model_validator(mode="before")
    @classmethod
    def _empty_folder_is_default(cls, data):
        """`MEDIA_IDENTICAL_FILES_PATH=` (empty) means the default folder. An empty path would
        otherwise become the current folder, the repository itself."""
        if isinstance(data, dict):
            return {
                k: v
                for k, v in data.items()
                if not (k in FOLDER_FIELDS and (v is None or str(v).strip() == ""))
            }
        return data

    @field_validator("nas_root", mode="before")
    @classmethod
    def _empty_is_unset(cls, value):
        return None if value in ("", None) else value

    def ensure_dirs(self) -> None:
        for path in (self.local_db_path.parent, self.work_dir, self.log_dir, self.inbox_path):
            path.mkdir(parents=True, exist_ok=True)

    def language_set(self) -> set[str]:
        return {c.strip().lower() for c in self.transcribe_languages.split(",") if c.strip()}

    @property
    def managed_roots(self) -> list[Path]:
        """Folders the tools write to: processed, unprocessed and identical files."""
        return [
            p.resolve()
            for p in (
                self.media_processed_files_path,
                self.media_unprocessed_files_path,
                self.media_identical_files_path,
            )
        ]

    @property
    def read_only_roots(self) -> list[Path]:
        """Folders holding originals; nothing may be written below them."""
        return [path.resolve() for _, path in self.import_roots]

    @property
    def import_roots(self) -> list[tuple[str, Path]]:
        """Folders the media manager may browse and import from (all hold originals)."""
        roots = [
            ("Sample files", self.media_sample_files_path),
            ("Trimming samples", self.trimming_samples_path),
            ("Inbox", self.inbox_path),
        ]
        if self.nas_root:
            roots.insert(0, ("NAS archive", self.nas_root))
        return roots


@lru_cache
def get_settings() -> Settings:
    return Settings()
