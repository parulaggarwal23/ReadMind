"""DEV-05 (model picker ignored) and DEV-06 (LLM quota / outage handling)."""
import sys
import types

import pytest

import rag.llm as llm


class FakeGemini:
    """Stands in for google-genai. `script` is a list of outcomes per call: Exception or answer text."""

    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.models = self

    def generate_content(self, model, contents, config=None):
        self.calls.append(model)
        outcome = self.script.pop(0) if self.script else self.last
        self.last = outcome
        if isinstance(outcome, Exception):
            raise outcome
        return types.SimpleNamespace(text=outcome)


class ClientError(Exception):
    pass


QUOTA = ClientError("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current quota. "
                    "Please retry in 41.5s.', 'status': 'RESOURCE_EXHAUSTED'}}")
OUTAGE = ClientError("503 UNAVAILABLE. {'error': {'code': 503, 'message': 'The model is overloaded.'}}")


@pytest.fixture
def gemini(monkeypatch, client):
    """Route LLM calls to a scripted fake Gemini; returns a setter for the script."""
    fake_types = types.ModuleType("google.genai.types")
    fake_types.GenerateContentConfig = lambda **kw: kw
    fake_types.HttpOptions = lambda **kw: kw
    genai = types.ModuleType("google.genai")
    genai.types = fake_types
    google = types.ModuleType("google")
    google.genai = genai
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)
    monkeypatch.setattr(llm, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm, "LLM_MODEL", "gemini-2.5-flash")
    monkeypatch.setattr(llm, "GEMINI_API_KEY", "A" * 39)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)  # no real waiting in tests

    stub = types.SimpleNamespace(stats={"github": "me/app"}, docs={})
    import api.main as m
    import rag.pipeline as p
    monkeypatch.setattr(m, "get_index", lambda slug: stub)
    monkeypatch.setattr(p, "get_index", lambda slug: stub)

    holder = {}

    def use(script):
        fake = FakeGemini(script)
        monkeypatch.setattr(llm, "_gemini", lambda: fake)
        holder["fake"] = fake
        return fake
    return use


ASK = {"repo": "me__app", "question": "Why does login rotate the session id?", "condition": "llm_only"}


@pytest.mark.issue("DEV-06")
@pytest.mark.journey("Ask a question")
def test_quota_exhausted_is_not_retried_and_is_readable(client, gemini):
    """When the free-tier quota is used up the user gets one clear message — no retry storm."""
    fake = gemini([QUOTA])
    r = client.post("/api/ask", json=ASK)
    assert len(fake.calls) == 1, f"{len(fake.calls)} provider calls for one question (retry storm)"
    assert r.status_code == 429, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, dict) and detail["code"] == "LLM_QUOTA"
    assert "ClientError" not in detail["message"] and detail["hint"]
    assert r.headers.get("Retry-After") == "41"


@pytest.mark.issue("DEV-06")
@pytest.mark.journey("Ask a question")
def test_outage_retries_are_bounded(client, gemini):
    """A provider outage is retried a few times with backoff, then reported as 'temporarily unavailable'."""
    fake = gemini([OUTAGE])
    r = client.post("/api/ask", json=ASK)
    assert len(fake.calls) <= 3, f"{len(fake.calls)} provider calls"
    assert r.status_code == 503 and r.json()["detail"]["code"] == "LLM_UNAVAILABLE"


@pytest.mark.issue("DEV-06")
@pytest.mark.journey("Ask a question")
def test_transient_outage_recovers(client, gemini):
    """One overloaded response followed by success still answers the user."""
    gemini([OUTAGE, "Rotation prevents session fixation."])
    r = client.post("/api/ask", json=ASK)
    assert r.status_code == 200 and "session fixation" in r.json()["answer"]


@pytest.mark.issue("DEV-06")
@pytest.mark.journey("Ask a question")
def test_answer_is_labelled_with_the_model_that_produced_it(client, gemini, monkeypatch):
    """If a fallback model answers, the answer (and the evaluation) must name that model."""
    monkeypatch.setattr(llm, "LLM_FALLBACK_MODELS", ["gemini-2.5-flash-lite"], raising=False)
    fake = gemini([QUOTA, "Answer from the fallback model."])
    r = client.post("/api/ask", json=ASK)
    assert r.status_code == 200, r.text
    assert r.json()["model"] == f"gemini:{fake.calls[-1]}", (r.json()["model"], fake.calls)


@pytest.mark.issue("DEV-06")
@pytest.mark.journey("Compare conditions")
def test_compare_stops_after_quota_error(client, gemini):
    """Compare runs 3 conditions; after a quota error it stops instead of burning 2 more questions' quota."""
    fake = gemini([QUOTA])
    r = client.post("/api/compare", json={"repo": "me__app", "question": "Why rotate the session?"})
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 3 and all(row.get("error") for row in rows)
    assert len(fake.calls) == 1, f"{len(fake.calls)} provider calls"
    assert rows[0].get("error_detail", {}).get("code") == "LLM_QUOTA"


@pytest.mark.issue("DEV-05")
@pytest.mark.journey("Choose a model")
def test_models_endpoint_lists_what_the_server_has(client):
    """The model menu is built from the server's real configuration, with availability."""
    r = client.get("/api/models")
    assert r.status_code == 200
    models = r.json()
    assert any(m["default"] for m in models)
    assert all({"id", "provider", "model", "available"} <= set(m) for m in models)


@pytest.mark.issue("DEV-05")
@pytest.mark.journey("Choose a model")
def test_selected_model_is_actually_used(client, monkeypatch):
    """Picking Qwen in the UI must send the question to Qwen and label the answer with it."""
    import requests

    stub = __import__("types").SimpleNamespace(stats={"github": "me/app"}, docs={})
    import api.main as m
    import rag.pipeline as p
    monkeypatch.setattr(m, "get_index", lambda slug: stub)
    monkeypatch.setattr(p, "get_index", lambda slug: stub)
    seen = {}

    class R:
        ok, status_code = True, 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"content": "Answer from qwen."}}

    def fake_post(url, json=None, **kw):
        seen["url"], seen["model"] = url, (json or {}).get("model")
        return R()
    monkeypatch.setattr(requests, "post", fake_post)

    r = client.post("/api/ask", json={**ASK, "model": "ollama:qwen2.5-coder:7b"})
    assert r.status_code == 200, r.text
    assert seen.get("model") == "qwen2.5-coder:7b", "the picked model was never called"
    assert r.json()["model"] == "ollama:qwen2.5-coder:7b"
    assert r.json()["answer"] == "Answer from qwen."


@pytest.mark.issue("DEV-05")
@pytest.mark.journey("Choose a model")
def test_unknown_model_is_rejected(client, monkeypatch):
    """A model the server does not offer is refused with a clear message."""
    stub = __import__("types").SimpleNamespace(stats={"github": "me/app"}, docs={})
    import api.main as m
    monkeypatch.setattr(m, "get_index", lambda slug: stub)
    r = client.post("/api/ask", json={**ASK, "model": "openai:gpt-9"})
    assert r.status_code == 400
