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


ALERT_KEY = "llm_credit_alert"


def set_credit_alert(session: Session, low: bool) -> None:
    """Remember that the API refused a call for lack of credit (True), or that a call worked
    again (False). Shown as a warning on every page (decided 2026-11-30)."""
    from datetime import UTC, datetime

    row = session.get(m.AppSetting, ALERT_KEY)
    if not low:
        if row is not None and row.value.get("value"):
            row.value = {"value": None}
        return
    if row is None:
        row = m.AppSetting(key=ALERT_KEY, value={})
        session.add(row)
    if not row.value.get("value"):
        row.value = {"value": {"since": datetime.now(UTC).isoformat()}}


def credit_alert(session: Session) -> dict[str, Any] | None:
    row = session.get(m.AppSetting, ALERT_KEY)
    return (row.value.get("value") or None) if row else None


def credit_level(session: Session, spent_usd: float, budget_usd: float) -> dict[str, str]:
    """Icon, color class and tooltip for the header: green below 50% of the credit spent, light
    green to 80%, orange to 100%, red when it is used up or the API refused a call for credit
    (decided 2026-11-30). Grey when no credit amount is set."""
    if credit_alert(session):
        return {"icon": "fa-battery-empty", "color": "red", "tip": "Credit used up"}
    if budget_usd <= 0:
        return {
            "icon": "fa-coins",
            "color": "none",
            "tip": "Set Claude API credit in Settings to see how much is left",
        }
    share = spent_usd / budget_usd
    left = f"about ${max(0.0, budget_usd - spent_usd):,.2f} left"
    if share >= 1:
        return {"icon": "fa-battery-empty", "color": "red", "tip": "Credit used up"}
    if share >= 0.8:
        return {"icon": "fa-battery-quarter", "color": "orange", "tip": f"Credit low, {left}"}
    if share >= 0.5:
        return {"icon": "fa-battery-three-quarters", "color": "lime", "tip": f"Credit, {left}"}
    return {"icon": "fa-battery-full", "color": "green", "tip": f"Credit, {left}"}


def credit_warning(session: Session, spent_usd: float, budget_usd: float) -> dict[str, Any] | None:
    """What the warning banner shows, or None. `low`: the API refused a call for lack of credit.
    `near`: the tracked spend reached 80% of the credit the person entered in Settings (0 = off)."""
    if credit_alert(session):
        return {"kind": "low"}
    if budget_usd > 0 and spent_usd >= 0.8 * budget_usd:
        return {
            "kind": "near",
            "spent": f"{spent_usd:,.2f}",
            "budget": f"{budget_usd:,.2f}",
            "left": f"{max(0.0, budget_usd - spent_usd):,.2f}",
        }
    return None
