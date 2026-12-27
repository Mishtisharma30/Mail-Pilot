from unittest.mock import MagicMock

import pytest

import app as mailpilot


@pytest.fixture
def client():
    mailpilot.app.config["TESTING"] = True
    return mailpilot.app.test_client()


def fake_service(messages=None, headers=None):
    """Build a MagicMock that mimics the Gmail API call chain."""
    service = MagicMock()
    msgs = service.users.return_value.messages.return_value
    msgs.list.return_value.execute.return_value = {"messages": messages or []}
    msgs.get.return_value.execute.return_value = {
        "payload": {"headers": headers or [
            {"name": "Subject", "value": "Hello"},
            {"name": "From", "value": "a@b.com"},
        ]},
        "snippet": "preview text",
    }
    return service, msgs


@pytest.fixture
def authed(monkeypatch):
    service, msgs = fake_service()
    monkeypatch.setattr(mailpilot, "get_gmail_service", lambda: service)
    return service, msgs


def test_healthz(client):
    assert client.get("/healthz").get_json() == {"status": "ok"}


def test_index_shows_login_when_unauthenticated(client, monkeypatch):
    monkeypatch.setattr(mailpilot, "get_gmail_service", lambda: None)
    assert b"Sign in with Google" in client.get("/").data


@pytest.mark.parametrize("method,path", [
    ("get", "/api/emails"), ("get", "/api/summary/1"), ("get", "/api/reply/1"),
    ("delete", "/api/delete/1"), ("post", "/api/archive/1"), ("post", "/api/label/1"),
])
def test_api_requires_auth(client, monkeypatch, method, path):
    monkeypatch.setattr(mailpilot, "get_gmail_service", lambda: None)
    resp = getattr(client, method)(path)
    assert resp.status_code == 401
    assert resp.get_json() == {"error": "auth_required"}


def test_get_service_returns_none_without_session(client):
    with mailpilot.app.test_request_context("/"):
        assert mailpilot.get_gmail_service() is None


def test_emails_are_categorized(client, authed, monkeypatch):
    service, msgs = authed
    msgs.list.return_value.execute.return_value = {"messages": [{"id": "m1"}]}
    monkeypatch.setattr(mailpilot, "ai_call", lambda *a, **k: "Jobs")
    data = client.get("/api/emails").get_json()
    assert data == [{"id": "m1", "subject": "Hello", "sender": "a@b.com",
                     "snippet": "preview text", "category": "Jobs"}]


def test_unexpected_llm_output_falls_back_to_other(client, authed, monkeypatch):
    _, msgs = authed
    msgs.list.return_value.execute.return_value = {"messages": [{"id": "m1"}]}
    monkeypatch.setattr(mailpilot, "ai_call", lambda *a, **k: "Definitely not a category")
    assert client.get("/api/emails").get_json()[0]["category"] == "Other"


def test_summary_and_reply(client, authed, monkeypatch):
    monkeypatch.setattr(mailpilot, "ai_call", lambda *a, **k: "LLM output")
    assert client.get("/api/summary/m1").get_json() == {"summary": "LLM output"}
    assert client.get("/api/reply/m1").get_json() == {"reply": "LLM output"}


def test_archive_removes_inbox_label(client, authed):
    _, msgs = authed
    assert client.post("/api/archive/m1").get_json() == {"status": "archived"}
    msgs.modify.assert_called_once_with(userId="me", id="m1", body={"removeLabelIds": ["INBOX"]})


def test_delete_moves_to_trash(client, authed):
    _, msgs = authed
    assert client.delete("/api/delete/m1").get_json() == {"status": "deleted"}
    msgs.trash.assert_called_once_with(userId="me", id="m1")


def test_label_rejects_unknown_category(client, authed):
    resp = client.post("/api/label/m1", json={"category": "Bogus"})
    assert resp.status_code == 400


def test_label_creates_label_when_missing(client, authed):
    service, msgs = authed
    labels = service.users.return_value.labels.return_value
    labels.list.return_value.execute.return_value = {"labels": []}
    labels.create.return_value.execute.return_value = {"id": "L1"}
    assert client.post("/api/label/m1", json={"category": "Jobs"}).get_json() == {"status": "labelled"}
    labels.create.assert_called_once_with(userId="me", body={"name": "AI/Jobs"})
    msgs.modify.assert_called_once_with(userId="me", id="m1", body={"addLabelIds": ["L1"]})


def test_callback_rejects_bad_state(client):
    with client.session_transaction() as s:
        s["oauth_state"] = "expected"
    resp = client.get("/oauth2callback?state=forged&code=x")
    assert resp.status_code == 302 and "creds" not in client.get("/").headers.get("Set-Cookie", "")


def test_logout_clears_session(client):
    with client.session_transaction() as s:
        s["creds"] = "{}"
    client.get("/logout")
    with client.session_transaction() as s:
        assert "creds" not in s


def test_category_match_is_case_and_punctuation_tolerant(client, authed, monkeypatch):
    _, msgs = authed
    msgs.list.return_value.execute.return_value = {"messages": [{"id": "m1"}]}
    monkeypatch.setattr(mailpilot, "ai_call", lambda *a, **k: " jobs. ")
    assert client.get("/api/emails").get_json()[0]["category"] == "Jobs"


def test_callback_without_session_state_does_not_crash(client):
    resp = client.get("/oauth2callback")
    assert resp.status_code == 302


def test_ai_call_handles_gpt_oss_and_empty_content(monkeypatch):
    calls = {}

    class Resp:
        choices = [type("C", (), {"message": type("M", (), {"content": None})()})()]

    class Completions:
        def create(self, **kw):
            calls.update(kw)
            return Resp()

    fake = type("G", (), {"chat": type("Ch", (), {"completions": Completions()})()})()
    monkeypatch.setattr(mailpilot, "get_groq_client", lambda: fake)
    monkeypatch.setattr(mailpilot, "GROQ_MODEL", "openai/gpt-oss-20b")
    assert mailpilot.ai_call("hi", max_tokens=10) == ""
    assert calls["max_tokens"] == 310
    assert calls["extra_body"] == {"reasoning_effort": "low"}
