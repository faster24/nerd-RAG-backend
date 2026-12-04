import asyncio
import json
import logging
import re
import shutil
import tempfile
from dataclasses import dataclass
from typing import List, Optional

from fastapi import status

from core.mongo import get_database
from core.settings import settings

logger = logging.getLogger(__name__)

# Fixed argv per provider; the prompt goes on stdin. Tools are off and the cwd is an empty
# temp dir, so the CLI can only answer, never read or change files on this machine.
PROVIDERS = {
    "claude": ["claude", "-p", "--output-format", "text", "--tools", "",
               "--strict-mcp-config", "--no-session-persistence", "--setting-sources", ""],
    "codex": ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-"],
    "gemini": ["gemini", "-p", "", "-o", "text", "--approval-mode", "plan"],
}
LOGIN_COMMANDS = {"claude": "claude auth login", "codex": "codex login", "gemini": "gemini"}
_LOGIN_HINTS = ("login", "log in", "log out", "sign in", "authenticat", "unauthorized", "401")
_LIMIT_HINTS = ("usage limit", "rate limit", "quota", "429")


class LLMError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_503_SERVICE_UNAVAILABLE):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class LLMReply:
    content: str


def installed() -> List[str]:
    return [name for name, argv in PROVIDERS.items() if shutil.which(argv[0])]


def resolve(provider: Optional[str]) -> str:
    available = installed()
    if provider in available:
        return provider
    if not available:
        raise LLMError("No AI CLI found. Install Claude Code, Codex or Gemini CLI on this machine.")
    return available[0]


def provider_for(user_id: Optional[str]) -> Optional[str]:
    if not user_id:
        return None
    user = get_database()["users"].find_one({"uid": user_id}, {"llm_provider": 1})
    return (user or {}).get("llm_provider")


def flatten(messages: List[dict]) -> str:
    """CLIs take one prompt, so the chat turns are written out as a transcript."""
    parts = []
    for m in messages:
        if m["role"] == "system":
            parts.append(m["content"])
        else:
            parts.append(f"{'Student' if m['role'] == 'user' else 'Tutor'}: {m['content']}")
    return "\n\n".join(parts)


def _error_for_output(provider: str, output: str) -> LLMError:
    # Never return 401/403: the frontend treats 401 as an expired StudyBuddy login
    lowered = output.lower()
    if any(h in lowered for h in _LIMIT_HINTS):
        return LLMError("Your AI plan has reached its usage limit. Please try again later.",
                        status.HTTP_429_TOO_MANY_REQUESTS)
    if any(h in lowered for h in _LOGIN_HINTS):
        return LLMError(f"{provider} is not logged in. Run `{LOGIN_COMMANDS[provider]}` once in a terminal.")
    return LLMError("The AI tutor could not process this request. Please try again.")


class CliClient:
    async def complete(self, messages: List[dict], provider: Optional[str] = None,
                       timeout: Optional[float] = None) -> LLMReply:
        provider = resolve(provider)
        with tempfile.TemporaryDirectory(prefix="studybuddy-llm-") as cwd:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *PROVIDERS[provider], cwd=cwd,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
            except OSError as e:
                logger.error(f"Could not start {provider}: {e}")
                raise LLMError(f"Could not start {provider}. Is it installed?")
            try:
                out, err = await asyncio.wait_for(
                    proc.communicate(flatten(messages).encode()), timeout or settings.llm_timeout_seconds
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                logger.warning(f"{provider} timed out")
                # An unauthenticated CLI may wait for an interactive login, which also ends here
                raise LLMError(f"The AI tutor took too long to respond. Check that {provider} is logged in "
                               f"(`{LOGIN_COMMANDS[provider]}`), then try again.")

        stdout, stderr = out.decode(errors="replace").strip(), err.decode(errors="replace").strip()
        if proc.returncode != 0 or not stdout:
            logger.error(f"{provider} failed (exit {proc.returncode}): {stderr[-500:] or stdout[-500:]}")
            raise _error_for_output(provider, f"{stderr}\n{stdout}")
        return LLMReply(content=stdout)

    async def complete_json(self, messages: List[dict], provider: Optional[str] = None) -> dict:
        """Ask for a JSON object and parse it. Models sometimes wrap JSON in code fences or prose."""
        reply = await self.complete(messages, provider, timeout=settings.llm_generation_timeout_seconds)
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


llm_client = CliClient()
