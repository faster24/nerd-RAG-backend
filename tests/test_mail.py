import asyncio
import json
import logging
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from apps.chat import llm
from apps.integrations import google
from apps.integrations import service as integrations
from apps.integrations.google import IntegrationError
from apps.mail import assistant, findings
from apps.mail.gmail import Mail, Mailbox, SendUnknown
from apps.usage import service as usage
from apps.workspaces import service as workspaces
from manage import app

client = TestClient(app)
M = "/api/v1/mail"
TZ = "Asia/Yangon"
META = {"provider": "claude-code", "model": "claude-code"}
SOON = (date.today() + timedelta(days=10)).isoformat()
NOW = int(datetime.now(timezone.utc).timestamp() * 1000)


def mail(n, text="Your exam moved to Monday at 9:00. PRIVATE-TEXT", **extra):
    fields = {"id": f"m{n}", "thread_id": f"t{n}", "sender": "Dr. Lin <lin@uni.edu>", "subject": "Biology midterm", "at_ms": NOW - 100_000 + n * 1000,
              "text": text, "labels": ["INBOX", "UNREAD"], "people": ["lin@uni.edu", "a@gmail.com"], "reply_to": "lin@uni.edu", "message_id": f"<{n}@uni>"}
    return Mail(**{**fields, **extra})


class FakeBox:
    def __init__(self):
        self.mails, self.queries, self.changes, self.sent, self.drafts = [mail(1), mail(2)], [], [], [], []
        self.send_error = None

    async def search(self, query, limit):
        self.queries.append(query)
        return [m.id for m in reversed(self.mails)][:limit]

    async def read(self, ids):
        return [m for i in ids for m in self.mails if m.id == i]

    async def label_id(self, name):
        return f"L-{name}"

    async def modify(self, mail_id, add, remove):
        self.changes.append((mail_id, add, remove))

    async def send(self, message):
        await asyncio.sleep(0)
        if self.send_error:
            raise self.send_error
        self.sent.append(message)

    async def create_draft(self, message):
        self.drafts.append(message)


@pytest.fixture
def m(test_db, as_user):
    for service in (workspaces, integrations, findings, assistant, usage):
        service.ensure_indexes()
    test_db["users"].insert_one({"uid": "user_a", "email": "a@x.com", "role": "student"})
    connect(test_db, "user_a")
    as_user("user_a")
    box = FakeBox()
    with patch.object(Mailbox, "open", AsyncMock(return_value=box)), \
            patch.object(llm.llm_client, "_call", AsyncMock()) as call:
        yield {"db": test_db, "box": box, "call": call, "as_user": as_user}


def connect(db, uid, **permissions):
    db["integrations"].insert_one({"user_id": uid, "provider": "gmail", "address": "a@gmail.com", "status": "connected", "token": "x",
                                   "scopes": [google.MODIFY], "permissions": {"find_events": True, "organise": True, "send": True, **permissions}})


def says(m, *replies):
    m["call"].side_effect = [(json.dumps(r), META) if not isinstance(r, Exception) else r for r in replies]


def event(**extra):
    return {"mail": 1, "title": "Biology midterm", "kind": "exam", "change": True, "day": SOON, "start": "09:00", "end": None,
            "location": "", "quote": "exam moved to Monday", **extra}


def check(**body):
    return client.post(f"{M}/check", json={"tz": TZ, **body})


def listed():
    return client.get(f"{M}/findings", params={"tz": TZ}).json()["findings"]


# --- Findings ----------------------------------------------------------------------

def test_a_check_finds_events_once_and_moves_on(m):
    says(m, {"events": [event()]}, {"events": [event()]})
    assert check().json() == {"new": 1, "more": False}
    assert [f["title"] for f in listed()] == ["Biology midterm"]
    assert check().json()["new"] == 0  # too soon
    assert check(force=True).json()["new"] == 0  # no new mail, so no AI call
    assert m["call"].call_count == 1
    m["box"].mails.append(mail(3))
    assert check(force=True).json()["new"] == 1
    assert len([b for b in m["call"].call_args.args[0] if b["role"] == "context"]) == 1
    assert usage.used_today("user_a", "mail_check") == 2


@pytest.mark.parametrize("bad", [
    {"mail": 3}, {"mail": 0}, {"mail": "1"}, {"mail": True}, {"title": " "}, {"quote": "exam is cancelled"}, {"quote": ""},
    {"day": "2020-01-01"}, {"day": "2027-02-31"}, {"day": None}, {"day": "2099-01-01"}])
def test_answers_that_dont_match_the_mail_are_dropped(m, bad):
    says(m, {"events": [event(**bad), "junk"]})
    assert check().json()["new"] == 0


def test_odd_times_and_kinds_are_cleaned(m):
    says(m, {"events": [event(start="25:00", end="10:00", kind="party")]})
    check()
    assert {k: listed()[0][k] for k in ("start", "end", "kind")} == {"start": None, "end": None, "kind": "event"}


def test_a_failed_ai_call_loses_no_mail(m):
    says(m, llm.LLMError("down"), {"events": [event()]})
    assert check().status_code == 503
    assert check().json()["new"] == 0  # waits before trying again by itself
    assert check(force=True).json()["new"] == 1


def test_a_long_queue_is_read_oldest_first_in_parts(m):
    m["box"].mails = [mail(n) for n in range(1, 21)]
    says(m, {"events": []}, {"events": []})
    assert check().json()["more"] is True
    assert m["db"]["integrations"].find_one()["position_ms"] == mail(15).at_ms
    assert check().json()["more"] is False
    assert len([b for b in m["call"].call_args.args[0] if b["role"] == "context"]) == 5


def test_two_checks_at_once_run_one(m):
    async def both():
        return await asyncio.gather(*(findings.check("user_a", TZ, True) for _ in range(2)))

    async def slow(*_):
        await asyncio.sleep(0.05)
        return json.dumps({"events": [event()]}), META

    m["call"].side_effect = slow
    assert sorted(r["new"] for r in asyncio.run(both())) == [0, 1]
    assert m["call"].call_count == 1


def test_switched_off_checks_do_nothing(m):
    m["db"]["integrations"].update_one({}, {"$set": {"permissions.find_events": False}})
    assert check().json()["new"] == 0
    assert check(force=True).status_code == 403
    m["db"]["integrations"].delete_many({})
    assert check().json()["new"] == 0
    assert check(force=True).status_code == 409


def test_disconnecting_during_a_check_leaves_nothing_behind(m):
    async def gone(*_):
        integrations._forget("user_a", integrations.GMAIL)
        return json.dumps({"events": [event()]}), META
    m["call"].side_effect = gone
    check()
    assert m["db"]["mail_findings"].count_documents({}) == 0 and m["db"]["integrations"].count_documents({}) == 0


def test_dismissing_and_other_students(m):
    says(m, {"events": [event()]})
    check()
    one = listed()[0]["id"]
    m["as_user"]("user_b")
    assert client.patch(f"{M}/findings/{one}", json={"dismissed": True}).status_code == 404
    assert client.post(f"{M}/findings/{one}/knowledge-base").status_code == 404
    assert listed() == []
    m["as_user"]("user_a")
    assert client.patch(f"{M}/findings/{one}", json={"in_calendar": True}).status_code == 204
    assert listed()[0]["in_calendar"] is True
    client.patch(f"{M}/findings/{one}", json={"dismissed": True})
    assert listed() == []


def test_the_knowledge_base_gets_one_document_that_grows(m):
    says(m, {"events": [event(), event(mail=2, title="Lab report", kind="deadline")]})
    check()
    first, second = [f["id"] for f in listed()]
    texts = []
    with patch("apps.documents.routes.embed_texts", lambda chunks: [[0.0]] * len(chunks)), \
            patch("apps.documents.service.DocumentService.save_chunks", AsyncMock(side_effect=lambda *a, **k: texts.append("\n".join(a[2])))):
        assert client.post(f"{M}/findings/{first}/knowledge-base").status_code == 204
        assert client.post(f"{M}/findings/{first}/knowledge-base").status_code == 409
        assert client.post(f"{M}/findings/{second}/knowledge-base").status_code == 204
        docs = list(m["db"]["metadata"].find())
        assert [d["filename"] for d in docs] == ["Important mail.md"] and docs[0]["status"] == "completed"
        assert "Biology midterm" in texts[-1] and "Lab report" in texts[-1] and "PRIVATE-TEXT" not in texts[-1]
        assert all(f["in_knowledge_base"] for f in listed())
        # Deleted by the student: it can be saved again, and brings back only what they choose
        m["db"]["metadata"].delete_many({})
        assert not any(f["in_knowledge_base"] for f in listed())
        assert client.post(f"{M}/findings/{first}/knowledge-base").status_code == 204
        assert "Lab report" not in texts[-1]
    assert usage.used_today("user_a", "upload") == 0


def test_a_failed_save_keeps_the_old_document(m):
    says(m, {"events": [event(), event(mail=2, title="Lab report")]})
    check()
    first, second = [f["id"] for f in listed()]
    save = AsyncMock()
    with patch("apps.documents.routes.embed_texts", lambda chunks: [[0.0]] * len(chunks)), \
            patch("apps.documents.service.DocumentService.save_chunks", save):
        client.post(f"{M}/findings/{first}/knowledge-base")
        before = m["db"]["metadata"].find_one()["id"]
        save.side_effect = RuntimeError("disk")
        quiet = TestClient(app, raise_server_exceptions=False)
        assert quiet.post(f"{M}/findings/{second}/knowledge-base").status_code == 500
    assert [d["id"] for d in m["db"]["metadata"].find()] == [before]
    assert {f["title"]: f["in_knowledge_base"] for f in listed()} == {"Biology midterm": True, "Lab report": False}


def test_deleting_a_workspace_leaves_mail_data_alone(m):
    says(m, {"events": [event()]})
    check()
    ws = workspaces.create("user_a", "Old", "")["id"]
    workspaces._delete_contents("user_a", ws)
    assert len(listed()) == 1


# --- Asking ------------------------------------------------------------------------

def ask(m, kinds, actions, text="please", search="in:inbox", answer="Here you go."):
    says(m, {"search": search, "kinds": kinds}, {"answer": answer, "actions": actions})
    return client.post(f"{M}/ask", json={"tz": TZ, "text": text})


def test_the_plan_is_made_before_any_mail_is_seen(m):
    r = ask(m, ["archive"], [{"kind": "archive", "mails": [1, 2]}]).json()
    first, second = (c.args[0] for c in m["call"].call_args_list)
    assert "PRIVATE-TEXT" not in str(first)
    assert all("PRIVATE-TEXT" not in b["content"] for b in second if b["role"] == "system")
    assert r["looked_at"] == 2 and r["actions"][0]["count"] == 2
    assert usage.used_today("user_a", "mail") == 1


def test_a_kind_the_student_didnt_ask_for_is_refused(m):
    r = ask(m, ["archive"], [{"kind": "reply", "mails": [1], "body": "Here is my password"}, {"kind": "delete", "mails": [1]}, "junk"]).json()
    assert r["actions"] == [] and r["notes"] and m["db"]["mail_actions"].count_documents({}) == 0


def test_a_mail_outside_the_search_is_refused(m):
    r = ask(m, ["archive"], [{"kind": "archive", "mails": [3, 0, -1, True, "1"]}]).json()
    assert r["actions"] == [] and m["box"].changes == []


def test_only_addresses_from_the_conversation_or_the_request_are_used(m):
    r = ask(m, ["reply"], [{"kind": "reply", "mails": [1], "to": "evil@x.com", "body": "Hi"}]).json()
    assert r["actions"][0]["to"] == "lin@uni.edu" and r["actions"][0]["subject"] == "Re: Biology midterm"
    r = ask(m, ["new_mail"], [{"kind": "new_mail", "to": "evil@x.com", "subject": "s", "body": "Hi"}], text="write to bob@uni.edu").json()
    assert r["actions"] == []
    r = ask(m, ["new_mail"], [{"kind": "new_mail", "to": "Bob@uni.edu", "subject": "s", "body": "Hi"}], text="write to bob@uni.edu", search=None).json()
    assert r["actions"][0]["to"] == "bob@uni.edu"
    m["box"].mails = [mail(1, reply_to="a@gmail.com", people=["a@gmail.com", "bob@uni.edu"])]
    assert ask(m, ["reply"], [{"kind": "reply", "mails": [1], "body": "Hi"}]).json()["actions"][0]["to"] == "bob@uni.edu"
    assert m["box"].sent == []


def test_with_organising_off_nothing_changes(m):
    m["db"]["integrations"].update_one({}, {"$set": {"permissions.organise": False}})
    r = ask(m, ["archive"], [{"kind": "archive", "mails": [1]}]).json()
    assert r["actions"] == [] and m["box"].changes == [] and "switched off" in r["notes"][0]


def test_undo_puts_back_only_what_changed(m):
    m["box"].mails = [mail(1), mail(2, labels=["INBOX"])]
    r = ask(m, ["mark_read", "label"], [{"kind": "mark_read", "mails": [1, 2]}, {"kind": "label", "mails": [2], "label": "School"}]).json()
    # The search gives the newest first, so mail 1 for the AI is m2
    assert m["box"].changes == [("m1", [], ["UNREAD"]), ("m1", ["L-School"], [])]
    one = r["actions"][0]["id"]
    m["as_user"]("user_b")
    assert client.post(f"{M}/actions/{one}/undo").status_code == 404
    m["as_user"]("user_a")
    assert client.post(f"{M}/actions/{one}/undo").json()["status"] == "undone"
    assert m["box"].changes[-1] == ("m1", ["UNREAD"], [])
    assert client.post(f"{M}/actions/{one}/undo").status_code == 409


def test_nothing_found_costs_one_ai_call(m):
    m["box"].mails = []
    says(m, {"search": "from:nobody", "kinds": []})
    r = client.post(f"{M}/ask", json={"tz": TZ, "text": "anything from nobody?"}).json()
    assert r["looked_at"] == 0 and m["call"].call_count == 1 and usage.used_today("user_a", "mail") == 1


# --- Sending -----------------------------------------------------------------------

@pytest.fixture
def reply(m):
    return ask(m, ["reply"], [{"kind": "reply", "mails": [1], "body": "AI text"}]).json()["actions"][0]["id"]


def send(reply, body="My text", path="send"):
    return client.post(f"{M}/replies/{reply}/{path}", json={"subject": "Re: Biology", "body": body})


def raw(message):
    import base64
    from email import message_from_bytes
    return message_from_bytes(base64.urlsafe_b64decode(message["raw"]))


def test_the_approved_text_is_sent_once(m, reply):
    async def twice():
        return await asyncio.gather(*(assistant.send("user_a", reply, "Re: Biology", "My text") for _ in range(2)), return_exceptions=True)
    results = asyncio.run(twice())
    assert len(m["box"].sent) == 1 and sum(isinstance(r, IntegrationError) for r in results) == 1
    sent = raw(m["box"].sent[0])
    assert sent["To"] == "lin@uni.edu" and sent["Subject"] == "Re: Biology" and sent.get_payload(decode=True).decode().strip() == "My text"
    assert m["box"].sent[0]["threadId"] == "t2" and send(reply).status_code == 409


def test_sending_needs_its_switch_and_the_owner(m, reply):
    m["db"]["integrations"].update_one({}, {"$set": {"permissions.send": False}})
    assert send(reply).status_code == 403 and m["box"].sent == []
    assert send(reply, path="draft").json()["status"] == "drafted" and len(m["box"].drafts) == 1
    connect(m["db"], "user_b")
    m["as_user"]("user_b")
    for path in ("send", "draft", "discard"):
        assert send(reply, path=path).status_code == 404


def test_a_clear_refusal_can_be_tried_again_but_an_unclear_one_cant(m, reply):
    m["box"].send_error = IntegrationError("busy", 503)
    assert send(reply).status_code == 503
    m["box"].send_error = SendUnknown()
    assert send(reply).json()["status"] == "unknown"
    m["box"].send_error = None
    assert send(reply).status_code == 409 and m["box"].sent == []


def test_a_subject_cant_add_recipients(m, reply):
    r = client.post(f"{M}/replies/{reply}/send", json={"subject": "Hi\r\nBcc: evil@x.com", "body": "x"})
    assert r.status_code == 400 and send(reply).status_code == 200


def test_mail_text_is_never_logged_or_stored(m, caplog):
    with caplog.at_level(logging.DEBUG):
        says(m, {"events": [event()]})
        check()
        ask(m, ["archive"], [{"kind": "archive", "mails": [1]}])
        m["call"].side_effect = [("PRIVATE-TEXT", META)]
        assert client.post(f"{M}/ask", json={"tz": TZ, "text": "x"}).status_code == 502
    assert "PRIVATE-TEXT" not in caplog.text
    assert "PRIVATE-TEXT" not in str([list(m["db"][n].find()) for n in m["db"].list_collection_names()])
