"""Read and change the Mac's Low Power Mode (`pmset lowpowermode`), for the portal header.

Changing it needs admin rights. First `sudo -n` is tried (works when the person has allowed
`pmset` without a password); otherwise macOS shows its own password dialog (osascript).
Other systems report no state, and the header shows nothing.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys

from mam.errors import MamError

log = logging.getLogger(__name__)


class PowerModeError(MamError):
    """The power mode could not be changed."""


def supported() -> bool:
    return sys.platform == "darwin"


def parse_low_power(pmset_output: str) -> bool | None:
    """True when `pmset -g` says Low Power Mode is on, None when it does not report it."""
    match = re.search(r"^\s*lowpowermode\s+(\d)", pmset_output, re.MULTILINE)
    return None if match is None else match.group(1) == "1"


def low_power_mode() -> bool | None:
    """Is Low Power Mode on? None when unknown (not a Mac, or a Mac without the setting)."""
    if not supported():
        return None
    try:
        out = subprocess.run(
            ["pmset", "-g"], capture_output=True, text=True, timeout=5, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_low_power(out)


def on_ac_power() -> bool:
    """True when the Mac draws from the power adapter (`pmset -g ps`)."""
    try:
        out = subprocess.run(
            ["pmset", "-g", "ps"], capture_output=True, text=True, timeout=5, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return "'Battery Power'" not in out


def set_low_power_mode(on: bool) -> None:
    """Switch Low Power Mode on or off; raises PowerModeError when it did not change."""
    if not supported():
        raise PowerModeError("Power mode can only be changed on a Mac")
    value = "1" if on else "0"
    # macOS keeps the setting per power source: change only the one in use, so full power on
    # the adapter does not also switch off Low Power Mode on battery.
    flag = "-c" if on_ac_power() else "-b"
    command = ["pmset", flag, "lowpowermode", value]
    try:
        quiet = subprocess.run(
            ["sudo", "-n", *command], capture_output=True, text=True, timeout=10, check=False
        )
        if quiet.returncode != 0:
            script = (
                f'do shell script "pmset {flag} lowpowermode {value}" with administrator privileges'
            )
            # The dialog waits for the person, so the timeout is long.
            ask = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if ask.returncode != 0:
                reason = "cancelled" if "-128" in ask.stderr else ask.stderr.strip()[:200]
                raise PowerModeError(f"Power mode not changed ({reason or 'refused'})")
    except (OSError, subprocess.SubprocessError) as exc:
        raise PowerModeError(f"Power mode not changed ({exc})") from exc
    log.info("Low Power Mode %s", "on" if on else "off")
