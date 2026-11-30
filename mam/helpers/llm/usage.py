"""What the Claude API calls have cost so far, for the portal's header (decided 2026-11-29).

Every billed answer is stored in `llm_cache` once (a cached answer is never billed again), so
that is the moment to count it. The totals live in `app_setting` (key `llm_usage`), which a
reset keeps, so clearing the cache does not lose the history. The first time, the totals are
started from what `llm_cache` already holds.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mam.helpers.local_db import models as m

KEY = "llm_usage"


def _cost_usd(tokens_in: int, tokens_out: int, price_in: float, price_out: float) -> float:
    return tokens_in * price_in / 1e6 + tokens_out * price_out / 1e6


def ensure_total(session: Session, prices: tuple[float, float]) -> m.AppSetting:
    """The stored total. The first time it is started from what `llm_cache` holds (every answer
    in it was billed once), so call this before a new answer is stored."""
    row = session.get(m.AppSetting, KEY)
    if row is None:
        past_in, past_out = session.execute(
            select(
                func.coalesce(func.sum(m.LlmCache.input_tokens), 0),
                func.coalesce(func.sum(m.LlmCache.output_tokens), 0),
            )
        ).one()
        past_in, past_out = int(past_in), int(past_out)
        total = {
            "input_tokens": past_in,
            "output_tokens": past_out,
            "cost_usd": _cost_usd(past_in, past_out, *prices),
        }
        row = m.AppSetting(key=KEY, value={"value": total})
        session.add(row)
        session.flush()
    return row


def add_usage(
    session: Session, tokens_in: int | None, tokens_out: int | None, prices: tuple[float, float]
) -> None:
    """Count one billed answer, in the caller's session (committed with it)."""
    row = ensure_total(session, prices)
    total = dict(row.value.get("value") or {})
    t_in, t_out = int(tokens_in or 0), int(tokens_out or 0)
    total["input_tokens"] = int(total.get("input_tokens", 0)) + t_in
    total["output_tokens"] = int(total.get("output_tokens", 0)) + t_out
    total["cost_usd"] = float(total.get("cost_usd", 0.0)) + _cost_usd(t_in, t_out, *prices)
    row.value = {"value": total}


def usage_total(session: Session, prices: tuple[float, float]) -> dict[str, Any]:
    """`input_tokens`, `output_tokens` and `cost_usd` of every billed answer so far."""
    value = ensure_total(session, prices).value.get("value") or {}
    return {
        "input_tokens": int(value.get("input_tokens", 0)),
        "output_tokens": int(value.get("output_tokens", 0)),
        "cost_usd": float(value.get("cost_usd", 0.0)),
    }
