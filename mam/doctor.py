"""Environment checks for `mam doctor`."""

from __future__ import annotations

import platform
import shutil
import sys
from dataclasses import dataclass

from mam.config import Settings


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def run_checks(settings: Settings) -> list[Check]:
    checks: list[Check] = []
    checks.append(Check("Python 3.12", sys.version_info[:2] == (3, 12), platform.python_version()))
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        checks.append(Check(tool, path is not None, path or "not found on PATH"))

    is_apple_silicon = sys.platform == "darwin" and platform.machine() == "arm64"
    if is_apple_silicon:
        try:
            import mlx_whisper  # noqa: F401

            checks.append(Check("mlx-whisper", True, "installed"))
        except ImportError:
            checks.append(
                Check(
                    "mlx-whisper",
                    False,
                    "not installed: run `uv sync` (needed by the class-discoverer)",
                    False,
                )
            )
    from mam.helpers.speaker_profile import model as speaker

    wrong = speaker.problem(speaker.model_path(settings))
    checks.append(
        Check(
            "speaker model",
            wrong is None,
            str(speaker.model_path(settings))
            if wrong is None
            else f"{wrong}: run `uv run mam speaker-model` (needed for the audience gain)",
            False,
        )
    )
    from mam.helpers.sanskrit_asr import model as sanskrit

    wrong = sanskrit.problem(sanskrit.model_dir(settings))
    checks.append(
        Check(
            "Sanskrit speech model",
            wrong is None,
            str(sanskrit.model_dir(settings))
            if wrong is None
            else f"{wrong}: run `uv run mam sanskrit-model` (needed for verses and prayers)",
            False,
        )
    )
    whisper_cli = shutil.which("whisper-cli")
    checks.append(
        Check(
            "whisper-cli",
            whisper_cli is not None,
            whisper_cli or "not found (needed on Windows by the class-discoverer)",
            required=not is_apple_silicon,
        )
    )

    try:
        settings.ensure_dirs()
        probe_file = settings.local_db_path.parent / ".write-test"
        probe_file.write_text("ok")
        probe_file.unlink()
        checks.append(Check("Local DB folder writable", True, str(settings.local_db_path)))
    except OSError as exc:
        checks.append(Check("Local DB folder writable", False, str(exc)))

    for label, folder in (
        ("Processed", settings.media_processed_files_path),
        ("Unprocessed", settings.media_unprocessed_files_path),
        ("Identical files", settings.media_identical_files_path),
    ):
        folder = folder.resolve()
        inside_ro = [r for r in settings.read_only_roots if r == folder or r in folder.parents]
        checks.append(
            Check(
                f"{label} path outside originals",
                not inside_ro,
                str(folder) if not inside_ro else f"{folder} is inside {inside_ro[0]}",
            )
        )
    checks.append(
        Check(
            "Sample files folder",
            settings.media_sample_files_path.is_dir(),
            str(settings.media_sample_files_path),
        )
    )

    missing = [
        name
        for name in (
            "baserow_api_token",
            "baserow_media_table_id",
            "baserow_travel_schedule_table_id",
            "baserow_category_terms_table_id",
        )
        if not getattr(settings, name)
    ]
    checks.append(
        Check(".env Baserow keys", not missing, "all set" if not missing else f"missing: {missing}")
    )
    if not missing:
        checks.extend(_baserow_checks(settings))
    checks.append(_baserow_switch_check())
    has_key = bool(settings.anthropic_api_key)
    checks.append(
        Check(
            "Claude API key",
            has_key,
            "set"
            if has_key
            else "ANTHROPIC_API_KEY is not in .env (needed by the content-discoverer; "
            "`ant auth login` also works)",
            required=False,
        )
    )
    if "BASEROW_APPLY" in _env_text():
        checks.append(
            Check(
                "BASEROW_APPLY in .env",
                False,
                "no longer used: use the Baserow writes switch in the portal; remove the line",
                required=False,
            )
        )
    return checks


def _env_text() -> str:
    from mam.config import REPO_ROOT

    env = REPO_ROOT / ".env"
    return env.read_text(encoding="utf-8") if env.exists() else ""


def _baserow_switch_check() -> Check:
    try:
        from mam.helpers.local_db import migrate
        from mam.helpers.local_db.app_settings import baserow_writes_enabled

        migrate()
        on = baserow_writes_enabled()
    except Exception as exc:  # report, don't crash the doctor
        return Check("Baserow writes switch", False, str(exc)[:200], required=False)
    return Check(
        "Baserow writes switch",
        True,
        "ON: runs write to the live table"
        if on
        else "off: nothing is written, rows are only logged",
        required=False,
    )


def _baserow_checks(settings: Settings) -> list[Check]:
    from mam.helpers.baserow import BaserowClient

    out: list[Check] = []
    try:
        with BaserowClient(settings) as client:
            for label, table in (
                ("media", client.media_table),
                ("travel_schedule", client.travel_table),
                ("category_terms_folder", client.category_table),
            ):
                fields = client.fields(table)
                out.append(Check(f"Baserow {label} table", True, f"{len(fields)} columns"))
    except Exception as exc:  # report, don't crash the doctor
        out.append(Check("Baserow reachable", False, str(exc)[:200]))
    return out
