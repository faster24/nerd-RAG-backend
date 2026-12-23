import asyncio
import base64
import logging
from email import message_from_bytes
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from apps.chat import llm
from apps.integrations.google import IntegrationError
from apps.mail import gmail


def b64(text, charset="utf-8"):
    return base64.urlsafe_b64encode(text.encode(charset)).decode().rstrip("=")


def part(mime, text, charset="utf-8", **extra):
    return {"mimeType": mime, "headers": [{"name": "Content-Type", "value": f"{mime}; charset={charset}"}],
            "body": {"data": b64(text, charset)}, **extra}


def answer(*responses):
    """A Mailbox whose requests get these answers in turn, and the list of requests it made."""
    seen, queue = [], list(responses)

    def handle(request):
        seen.append(request)
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    real = httpx.AsyncClient
    return patch.object(gmail.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw)), seen


def test_plain_text_wins_over_html_and_attachments_are_ignored():
    payload = {"mimeType": "multipart/mixed", "parts": [
        {"mimeType": "multipart/alternative", "parts": [part("text/plain", "Exam at 9"), part("text/html", "<b>HTML</b>")]},
        part("text/plain", "ATTACHED", filename="notes.txt")]}
    assert gmail.text_of(payload) == "Exam at 9"


def test_html_only_mail_loses_scripts_styles_and_tags():
    html = "<head><title>T</title><style>p{}</style></head><p>Exam&nbsp;on <b>Monday</b></p><script>alert(1)</script><div>Room 4</div>"
    assert gmail.text_of(part("text/html", html)) == "Exam on Monday\nRoom 4"


def test_other_and_unknown_charsets():
    assert gmail.text_of(part("text/plain", "Prüfung", "iso-8859-1")) == "Prüfung"
    odd = part("text/plain", "ok")
    odd["headers"][0]["value"] = "text/plain; charset=made-up"
    assert gmail.text_of(odd) == "ok"


def test_parse_collects_the_people_in_the_conversation():
    mail = gmail.parse({"id": "m", "threadId": "t", "internalDate": "5", "snippet": "short", "payload": {"headers": [
        {"name": "From", "value": "Dr. Lin <Lin@Uni.edu>"}, {"name": "Reply-To", "value": "office@uni.edu"},
        {"name": "To", "value": '"Me, A" <a@gmail.com>'}, {"name": "Cc", "value": "b@x.com"}]}})
    assert mail.people == ["lin@uni.edu", "office@uni.edu", "a@gmail.com", "b@x.com"]
    assert mail.reply_to == "office@uni.edu" and mail.text == "short"


def test_compose_keeps_the_thread_and_refuses_extra_headers():
    out = gmail.compose("lin@uni.edu", "Re: Exam", "Tak, dziękuję", {"thread_id": "t", "message_id": "<2@x>", "references": "<1@x>"})
    sent = message_from_bytes(base64.urlsafe_b64decode(out["raw"]))
    assert out["threadId"] == "t" and sent["References"] == "<1@x> <2@x>" and sent["In-Reply-To"] == "<2@x>"
    assert sent.get_payload(decode=True).decode().strip() == "Tak, dziękuję"
    with pytest.raises(IntegrationError):
        gmail.compose("lin@uni.edu", "Hi\r\nBcc: evil@x.com", "text")


def test_search_follows_pages_up_to_the_limit():
    patched, seen = answer(httpx.Response(200, json={"messages": [{"id": "1"}, {"id": "2"}], "nextPageToken": "P"}),
                           httpx.Response(200, json={"messages": [{"id": "3"}, {"id": "4"}], "nextPageToken": "Q"}))
    with patched:
        assert asyncio.run(gmail.Mailbox("u", "T").search("in:inbox", 3)) == ["1", "2", "3"]
    assert seen[1].url.params["pageToken"] == "P" and seen[0].headers["authorization"] == "Bearer T"


def test_deleted_mail_is_left_out():
    patched, _ = answer(httpx.Response(404), httpx.Response(200, json={"id": "2", "threadId": "t"}))
    with patched:
        assert [m.id for m in asyncio.run(gmail.Mailbox("u", "T").read(["1", "2"]))] == ["2"]


def test_a_401_from_gmail_asks_to_reconnect():
    patched, _ = answer(httpx.Response(401))
    with patched, patch.object(gmail.integrations, "needs_reconnect", return_value=IntegrationError("again", 409)) as mark:
        with pytest.raises(IntegrationError) as e:
            asyncio.run(gmail.Mailbox("u", "T").search("x", 1))
    assert e.value.status_code == 409
    mark.assert_called_once_with("u")


@pytest.mark.parametrize("reply, error", [
    (httpx.ReadTimeout("slow"), gmail.SendUnknown), (httpx.Response(503), gmail.SendUnknown),
    (httpx.ConnectError("down"), IntegrationError), (httpx.Response(400, json={"error": "SECRET"}), IntegrationError),
    (httpx.Response(429), IntegrationError)])
def test_only_an_unclear_send_is_unknown(reply, error):
    patched, _ = answer(reply)
    with patched, pytest.raises(error) as e:
        asyncio.run(gmail.Mailbox("u", "T").send({"raw": "x"}))
    assert "SECRET" not in str(e.value)


def test_an_existing_label_is_reused_whatever_its_case():
    patched, seen = answer(httpx.Response(200, json={"labels": [{"id": "L1", "name": "School", "type": "user"}]}))
    with patched:
        assert asyncio.run(gmail.Mailbox("u", "T").label_id("school")) == "L1"
    assert len(seen) == 1


def test_mail_replies_are_not_logged(caplog):
    meta = {"provider": "p", "model": "m"}
    with patch.object(llm.usage, "check_allowed"), patch.object(llm.usage, "record", return_value="1"), \
            patch.object(llm.llm_client, "_call", AsyncMock(return_value=("PRIVATE-MAIL not json", meta))), caplog.at_level(logging.DEBUG):
        for task in ("mail", "mail_check"):
            with pytest.raises(llm.LLMError):
                asyncio.run(llm.llm_client.complete_json([], user_id="u", task=task))
    assert "PRIVATE-MAIL" not in caplog.text and "characters, not logged" in caplog.text
