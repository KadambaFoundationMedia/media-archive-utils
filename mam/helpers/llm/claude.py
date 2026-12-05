"""The Claude API provider (default). Key from `.env` (`ANTHROPIC_API_KEY`)."""

from __future__ import annotations

import logging

from mam.config import Settings
from mam.helpers.llm.base import LLMError, LLMReply

log = logging.getLogger(__name__)


CREDIT_MESSAGE = (
    "The Claude API credit is used up. Add credit in the Anthropic Console (Billing), "
    "then retry the file"
)


def is_credit_error(status: int, message: str) -> bool:
    """The API answers an empty prepaid balance with a 400 (older: 402) whose message says
    "Your credit balance is too low to access the Anthropic API"; a spend limit set by the
    organisation is a 400 too, so the message decides."""
    text = message.lower()
    return status in (400, 402) and ("credit balance" in text or "billing" in text)


class ClaudeProvider:
    name = "claude"

    def __init__(self, settings: Settings, client=None) -> None:
        self.model = settings.llm_model
        self.effort = settings.llm_effort
        self._client = client
        self._settings = settings
        # (input, output) tokens of every response the API billed, also one that was refused,
        # cut off or empty; `mam.helpers.llm.count_billed` moves them into the total
        self.billed: list[tuple[int, int]] = []
        # True after a call the API refused for lack of credit, False after one that worked,
        # None before any call; `count_billed` turns it into the portal's credit warning
        self.credit_low: bool | None = None

    @property
    def client(self):
        if self._client is None:
            import anthropic

            key = self._settings.anthropic_api_key or None  # None: the SDK's own credentials
            self._client = anthropic.Anthropic(api_key=key, timeout=self._settings.llm_timeout_s)
        return self._client

    def complete(self, system: str, user: str, *, max_tokens: int = 16000) -> LLMReply:
        import anthropic

        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                output_config={"effort": self.effort},
                messages=[{"role": "user", "content": user}],
            )
        except anthropic.AuthenticationError as exc:
            raise LLMError(
                "The Claude API key is missing or wrong. Set ANTHROPIC_API_KEY in .env"
            ) from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("The Claude API is busy (rate limit). Retry the file later") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(
                "The Claude API cannot be reached. Check the internet connection"
            ) from exc
        except anthropic.APIStatusError as exc:
            if is_credit_error(exc.status_code, str(exc.message)):
                self.credit_low = True
                raise LLMError(CREDIT_MESSAGE) from exc
            raise LLMError(
                f"The Claude API refused the request ({exc.status_code}): {exc.message}"
            ) from exc
        self.credit_low = False
        usage = response.usage
        self.billed.append(
            (getattr(usage, "input_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0)
        )
        if response.stop_reason == "refusal":
            raise LLMError("The model declined to write about this recording")
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        if not text:
            raise LLMError("The model returned no text")
        if response.stop_reason == "max_tokens":
            raise LLMError("The model's answer was cut off (max_tokens)")
        return LLMReply(
            text,
            self.name,
            self.model,
            getattr(usage, "input_tokens", None),
            getattr(usage, "output_tokens", None),
        )
