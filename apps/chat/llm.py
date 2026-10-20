import json
import logging
import re
from dataclasses import dataclass
from typing import List, Optional

import httpx
from fastapi import status

from core.settings import settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_503_SERVICE_UNAVAILABLE):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class LLMReply:
    content: str
    # Provider-specific reasoning blocks; must be sent back unmodified on later turns
    reasoning_details: Optional[list] = None


def _error_for_status(status_code: int, detail: str) -> LLMError:
    # Never surface 401/403 to the client: the frontend treats 401 as an expired login
    if status_code in (401, 403):
        return LLMError("The AI tutor is not configured correctly.")
    if status_code == 402:
        return LLMError("The AI tutor has run out of credits.")
    if status_code == 429:
        return LLMError(
            "The AI tutor has reached its usage limit. Please try again later.",
            status.HTTP_429_TOO_MANY_REQUESTS,
        )
    if status_code == 408 or status_code >= 500:
        return LLMError("The AI tutor is busy right now. Please try again in a moment.")
    logger.error(f"OpenRouter request rejected ({status_code}): {detail}")
    return LLMError("The AI tutor could not process this request.", status.HTTP_502_BAD_GATEWAY)


class OpenRouterClient:
    async def complete(self, messages: List[dict], timeout: Optional[float] = None) -> LLMReply:
        if not settings.openrouter_api_key:
            raise LLMError("The AI tutor is not configured. Set OPENROUTER_API_KEY.")

        payload = {"model": settings.openrouter_model, "messages": messages}
        if settings.openrouter_reasoning_enabled:
            payload["reasoning"] = {"enabled": True}

        headers = {
            "Authorization": f"Bearer {settings.openrouter_api_key}",
            "Content-Type": "application/json",
            "X-Title": settings.app_name,
        }

        # No automatic retries: on the free tier every retry counts against the daily quota
        try:
            async with httpx.AsyncClient(timeout=timeout or settings.llm_timeout_seconds) as client:
                response = await client.post(
                    f"{settings.openrouter_base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
        except httpx.TimeoutException:
            logger.warning("OpenRouter request timed out")
            raise LLMError("The AI tutor took too long to respond. Please try again.")
        except httpx.HTTPError as e:
            logger.error(f"OpenRouter request failed: {e}")
            raise LLMError("The AI tutor is unreachable right now. Please try again.")

        try:
            data = response.json()
        except ValueError:
            data = {}

        if response.status_code != 200:
            raise _error_for_status(response.status_code, str(data.get("error", response.text))[:500])

        # OpenRouter can also report upstream failures inside a 200 body
        if data.get("error"):
            error = data["error"]
            code = error.get("code") if isinstance(error, dict) else None
            raise _error_for_status(code if isinstance(code, int) else 502, str(error)[:500])

        choices = data.get("choices") or []
        if not choices:
            logger.error(f"OpenRouter returned no choices: {str(data)[:500]}")
            raise LLMError("The AI tutor returned an empty response.", status.HTTP_502_BAD_GATEWAY)

        message = choices[0].get("message") or {}
        content = message.get("content") or ""
        if not content.strip():
            raise LLMError("The AI tutor returned an empty response.", status.HTTP_502_BAD_GATEWAY)

        return LLMReply(content=content, reasoning_details=message.get("reasoning_details"))

    async def complete_json(self, messages: List[dict]) -> dict:
        """Ask for a JSON object and parse it. Models sometimes wrap JSON in code fences or prose."""
        reply = await self.complete(messages, timeout=settings.llm_generation_timeout_seconds)
        parsed = parse_json_object(reply.content)
        if parsed is None:
            logger.error(f"LLM returned non-JSON content: {reply.content[:500]}")
            raise LLMError(
                "The AI tutor returned an invalid response. Please try again.",
                status.HTTP_502_BAD_GATEWAY,
            )
        return parsed


def parse_json_object(text: str) -> Optional[dict]:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()

    try:
        value = json.loads(text)
    except ValueError:
        # Fall back to the outermost {...} span, in case the model added prose around it
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            value = json.loads(text[start:end + 1])
        except ValueError:
            return None

    return value if isinstance(value, dict) else None


llm_client = OpenRouterClient()
