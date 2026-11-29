"""Overwrite policy for updating existing media rows (SPEC.md section 6).

- Only empty fields are filled; values a person entered are never overwritten.
- `notes` gets a dated entry appended.
- Multiple-select fields (e.g. `language`) are merged as a union.
Conflicts (a different non-empty value) are returned so they can be proposed on the review page.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

APPEND_FIELDS = {"notes", "alternative_links"}


def is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value is False


def _plain(value: Any) -> Any:
    """Reduce Baserow select objects ({"id", "value", "color"}) to their value."""
    if isinstance(value, dict) and "value" in value:
        return value["value"]
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


@dataclass
class MergeResult:
    payload: dict[str, Any] = field(default_factory=dict)
    conflicts: dict[str, tuple[Any, Any]] = field(default_factory=dict)  # field -> (current, new)


def _may_replace(name: str, old: Any, overwrite: Any, replaceable: Any) -> bool:
    if name in overwrite:
        return True
    check = (replaceable or {}).get(name)
    return bool(check and check(old))


def merge_update(
    current: dict[str, Any],
    proposed: dict[str, Any],
    *,
    multi_select_fields: set[str],
    tool: str,
    today: date | None = None,
    overwrite: set[str] | frozenset = frozenset(),
    replaceable: Mapping[str, Callable[[Any], bool]] | None = None,
) -> MergeResult:
    """`overwrite`: fields whose new value replaces the old one, e.g. the file location (it
    follows the file) or everything a person saved themselves. `replaceable`: fields whose old
    value is replaced only when the function says it is a placeholder (a title that only says
    the type)."""
    result = MergeResult()
    stamp = (today or date.today()).isoformat()
    for name, new in proposed.items():
        old = _plain(current.get(name))
        if new is None and name in overwrite:
            if not is_empty(old):
                result.payload[name] = None  # a person cleared it
            continue
        if is_empty(new):
            continue
        if name in APPEND_FIELDS:
            # Only lines that are not there yet, so saving again never repeats a note.
            lines = [
                ln
                for ln in str(new).splitlines()
                if ln.strip() and ln.strip() not in str(old or "")
            ]
            if not lines:
                continue
            entry = f"[{stamp} {tool}] " + "\n".join(lines)
            result.payload[name] = f"{old}\n{entry}" if old else entry
        elif name in multi_select_fields:
            old_list = list(old or [])
            merged = old_list + [v for v in new if v not in old_list]
            if merged != old_list:
                result.payload[name] = merged
        elif is_empty(old) or (
            str(old) != str(new) and _may_replace(name, old, overwrite, replaceable)
        ):
            result.payload[name] = new
        elif str(old) != str(new):
            result.conflicts[name] = (old, new)
    return result
