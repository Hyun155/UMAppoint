import pytest

from app.routers import chatbot


def test_chatbot_returns_authenticated_help(client, auth_headers_student):
    res = client.post(
        "/api/chat/message",
        headers=auth_headers_student,
        json={"message": "How do I book an appointment?"},
    )
    assert res.status_code == 200
    payload = res.json()
    assert isinstance(payload.get("answer"), str)
    assert payload["answer"]
    assert isinstance(payload.get("suggestions"), list)


def test_chatbot_rejects_unauthenticated_requests(client):
    res = client.post("/api/chat/message", json={"message": "How do I book?"})
    assert res.status_code == 401


@pytest.mark.parametrize("message", ["", " \t\n ", "x" * 1001])
def test_chatbot_validates_empty_messages(client, auth_headers_student, message):
    res = client.post(
        "/api/chat/message",
        headers=auth_headers_student,
        json={"message": message},
    )
    assert res.status_code == 422


def test_chatbot_uses_gemini_when_api_key_configured(client, auth_headers_student, monkeypatch):
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "You have 1 pending consultation with Dr. Nurul."}]
                        }
                    }
                ]
            }

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return FakeResp()

    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(chatbot.httpx, "post", fake_post)

    res = client.post(
        "/api/chat/message",
        headers=auth_headers_student,
        json={"message": "Summarize my consultations"},
    )
    assert res.status_code == 200
    assert "Dr. Nurul" in res.json()["answer"]
    assert captured["headers"]["x-goog-api-key"] == "fake-gemini-key"
    assert "LIVE DATABASE CONTEXT" in captured["json"]["systemInstruction"]["parts"][0]["text"]


def test_chatbot_falls_back_if_gemini_fails(client, auth_headers_student, monkeypatch):
    def broken_post(*args, **kwargs):
        raise RuntimeError("Gemini offline")

    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(chatbot.httpx, "post", broken_post)

    res = client.post(
        "/api/chat/message",
        headers=auth_headers_student,
        json={"message": "What does pending mean?"},
    )
    assert res.status_code == 200
    assert "Pending means" in res.json()["answer"]
