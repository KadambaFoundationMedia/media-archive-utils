"""List prices of the Claude models in US dollars per million tokens (input, output), checked
2026-11-30 against Anthropic's model overview. They only show what a run cost (the Anthropic
Console is the bill); a model that is not listed is priced like Sonnet 5.5."""

from __future__ import annotations

PRICES: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-fable-5-1": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
DEFAULT = (2.0, 10.0)


def prices_for(model: str | None) -> tuple[float, float]:
    """(input, output) dollars per million tokens for the model id."""
    return PRICES.get((model or "").strip(), DEFAULT)
