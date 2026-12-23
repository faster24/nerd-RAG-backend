from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from apps.chat import llm
from apps.chat.llm import ApiClient, CliClient, LLMError, validate_api_config
from apps.usage import service as usage

HI = [{"role": "user", "content": "hi"}]
PRICES = '{"acme/small": {"input_per_mtok": 1.0, "output_per_mtok": 4.0}}'


def _response(content="hello", prompt=1000, completion=500):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                           usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion))


@pytest.fixture
def api_settings(monkeypatch):
    for task in ("chat", "flashcards", "quizzes", "notebook", "mail", "mail_check"):
        monkeypatch.setattr(f"core.settings.settings.llm_model_{task}", "acme/small")
    monkeypatch.setattr("core.settings.settings.llm_price_overrides_json", PRICES)


@pytest.fixture
def student(test_db):
    test_db["users"].insert_one({"uid": "s1", "email": "s1@x.com", "role": "student"})
    return "s1"


@pytest.mark.asyncio
async def test_api_call_records_tokens_and_cost(api_settings, student, test_db):
    with patch("apps.chat.llm.litellm.acompletion", AsyncMock(return_value=_response())) as call:
        reply = await ApiClient().complete(HI, user_id=student, task="chat")
    assert reply.content == "hello"
    assert call.call_args.kwargs["model"] == "acme/small"
    rec = test_db["ai_usage"].find_one()
    assert (rec["mode"], rec["provider"], rec["input_tokens"], rec["output_tokens"]) == ("api", "acme", 1000, 500)
    assert rec["cost_usd"] == pytest.approx(1000 * 1e-6 + 500 * 4e-6)
    assert rec["counted"] is False  # the feature marks it counted once the result is usable
    assert str(rec["_id"]) == reply.usage_id


@pytest.mark.asyncio
async def test_gate_refuses_before_any_provider_call(api_settings, student, monkeypatch):
    monkeypatch.setattr("core.settings.settings.limit_chat_per_day", 0)
    with patch("apps.chat.llm.litellm.acompletion", AsyncMock()) as call, pytest.raises(LLMError) as e:
        await ApiClient().complete(HI, user_id=student, task="chat")
    assert e.value.status_code == 429
    call.assert_not_called()


@pytest.mark.asyncio
async def test_billed_empty_reply_is_recorded_then_fails(api_settings, student, test_db):
    with patch("apps.chat.llm.litellm.acompletion", AsyncMock(return_value=_response(content=""))), \
         pytest.raises(LLMError):
        await ApiClient().complete(HI, user_id=student, task="chat")
    assert usage.spend_today_utc() > 0


@pytest.mark.asyncio
async def test_provider_error_is_never_401_and_not_recorded(api_settings, student, test_db):
    with patch("apps.chat.llm.litellm.acompletion", AsyncMock(side_effect=RuntimeError("bad key"))), \
         pytest.raises(LLMError) as e:
        await ApiClient().complete(HI, user_id=student, task="chat")
    assert e.value.status_code == 503
    assert test_db["ai_usage"].count_documents({}) == 0


@pytest.mark.asyncio
async def test_cli_records_zero_cost(student, test_db):
    with patch.object(CliClient, "_call", AsyncMock(return_value=("ok", {"provider": "claude-code", "model": "claude-code"}))):
        await CliClient().complete(HI, user_id=student, task="chat")
    rec = test_db["ai_usage"].find_one()
    assert (rec["mode"], rec["cost_usd"]) == ("cli", 0.0)


def test_startup_check(monkeypatch, api_settings):
    monkeypatch.setattr("core.settings.settings.llm_mode", "api")
    validate_api_config()  # every model priced through the override
    monkeypatch.setattr("core.settings.settings.llm_price_overrides_json", "")
    monkeypatch.setattr(llm.litellm, "get_model_info", lambda m: (_ for _ in ()).throw(Exception("unknown")))
    with pytest.raises(RuntimeError, match="no price known"):
        validate_api_config()
    monkeypatch.setattr("core.settings.settings.llm_model_quizzes", "")
    with pytest.raises(RuntimeError, match="LLM_MODEL_QUIZZES"):
        validate_api_config()


def test_startup_check_skipped_in_cli_mode(monkeypatch):
    monkeypatch.setattr("core.settings.settings.llm_mode", "cli")
    validate_api_config()
