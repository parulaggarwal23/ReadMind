"""One interface over several LLM providers: gemini | openai | ollama | mock.
`mock` needs no API key and is used by tests/CI.

Production behaviour (DEV-05 / DEV-06):
  * per-request model override (the model picked in the UI) via `use_model()`;
  * one retry budget for the whole call: LLM_MAX_ATTEMPTS attempts inside LLM_DEADLINE_S seconds,
    and NO retries for errors that cannot succeed on retry (quota exhausted, bad key, bad request);
  * optional fallback models only when LLM_FALLBACK_MODELS is set, and the model that really answered
    is reported back (`last_model_used()`), so the UI and the evaluation never mislabel an answer;
  * every failure is raised as LLMError with a stable code the API turns into a readable message.
"""
from __future__ import annotations
import contextvars
import json
import os
import re
import time
from contextlib import contextmanager
from functools import lru_cache

import requests

from config import GEMINI_API_KEY, LLM_MODEL, LLM_PROVIDER, OLLAMA_URL, OPENAI_API_KEY
from devops import faults

LLM_DEADLINE_S = float(os.getenv("LLM_DEADLINE_S", "60"))
LLM_MAX_ATTEMPTS = int(os.getenv("LLM_MAX_ATTEMPTS", "3"))
LLM_FALLBACK_MODELS = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip()]

_override: contextvars.ContextVar = contextvars.ContextVar("llm_override", default=None)
_used: contextvars.ContextVar = contextvars.ContextVar("llm_used", default=None)
calls_made = 0  # provider calls in this process (tests assert there is no retry storm)


class LLMError(RuntimeError):
    """A classified LLM failure.  code: LLM_QUOTA | LLM_AUTH | LLM_UNAVAILABLE | LLM_TIMEOUT |
    LLM_BAD_REQUEST | LLM_NOT_CONFIGURED | LLM_ERROR"""

    HTTP_STATUS = {"LLM_QUOTA": 429, "LLM_AUTH": 503, "LLM_NOT_CONFIGURED": 503, "LLM_UNAVAILABLE": 503,
                   "LLM_TIMEOUT": 504, "LLM_BAD_REQUEST": 502, "LLM_ERROR": 502}
    MESSAGES = {
        "LLM_QUOTA": "The AI provider's quota is used up.",
        "LLM_AUTH": "The LLM API key is invalid or not allowed to use this model.",
        "LLM_NOT_CONFIGURED": "No LLM API key is configured on the server.",
        "LLM_UNAVAILABLE": "The AI provider is temporarily unavailable.",
        "LLM_TIMEOUT": "The AI provider took too long to answer.",
        "LLM_BAD_REQUEST": "The AI provider rejected the request.",
        "LLM_ERROR": "The AI provider returned an unexpected error.",
    }
    HINTS = {
        "LLM_QUOTA": "Wait and try again, or switch model in the top bar.",
        "LLM_AUTH": "Check the GEMINI_API_KEY secret (k8s/secret.yaml or .env) and restart the backend.",
        "LLM_NOT_CONFIGURED": "Set GEMINI_API_KEY in .env (or LLM_PROVIDER=ollama for a local model).",
        "LLM_UNAVAILABLE": "Try again in a minute.",
        "LLM_TIMEOUT": "Try again, ask a narrower question, or pick a faster model.",
        "LLM_BAD_REQUEST": "Try a shorter question.",
        "LLM_ERROR": "Try again; if it keeps happening check the backend logs.",
    }

    def __init__(self, code: str, provider_message: str = "", retry_after: int | None = None,
                 model: str = "", attempts: int = 0):
        self.code, self.provider_message, self.retry_after = code, provider_message, retry_after
        self.model, self.attempts = model, attempts
        msg = self.MESSAGES.get(code, self.MESSAGES["LLM_ERROR"])
        if retry_after:
            msg += f" Try again in about {retry_after} s."
        super().__init__(msg)

    @property
    def status(self) -> int:
        return self.HTTP_STATUS.get(self.code, 502)

    def detail(self) -> dict:
        return {"code": self.code, "message": str(self), "hint": self.HINTS.get(self.code, ""),
                "retry_after": self.retry_after, "model": self.model, "attempts": self.attempts,
                "provider_message": self.provider_message[:300]}


RETRYABLE = {"LLM_UNAVAILABLE", "LLM_TIMEOUT", "LLM_ERROR"}


def classify_error(e: Exception) -> tuple[str, int | None]:
    """Provider exception -> (code, retry_after_seconds)."""
    if isinstance(e, LLMError):
        return e.code, e.retry_after
    text = f"{type(e).__name__}: {e}".lower()
    retry = None
    m = re.search(r"retry in (\d+(?:\.\d+)?)\s*s", text) or re.search(r"retrydelay['\": ]+(\d+)", text)
    if m:
        retry = int(float(m.group(1)))
    if any(k in text for k in ("429", "resource_exhausted", "quota", "rate limit", "ratelimit")):
        return "LLM_QUOTA", retry
    if any(k in text for k in ("api key not valid", "api_key_invalid", "permission_denied", "401",
                               "unauthenticated", "invalid api key", "incorrect api key", "403")):
        return "LLM_AUTH", None
    if any(k in text for k in ("timeout", "timed out", "deadline", "readtimeout", "504")):
        return "LLM_TIMEOUT", None
    if any(k in text for k in ("503", "unavailable", "overloaded", "500", "internal", "connection",
                               "502", "bad gateway")):
        return "LLM_UNAVAILABLE", retry
    if any(k in text for k in ("400", "invalid_argument", "bad request", "404", "not found")):
        return "LLM_BAD_REQUEST", None
    return "LLM_ERROR", None


@contextmanager
def use_model(provider: str | None, model: str | None):
    """Run LLM calls in this block with another provider/model (the model picked in the UI)."""
    token = _override.set((provider, model) if provider and model else None)
    try:
        yield
    finally:
        _override.reset(token)


def resolve(provider: str | None = None, model: str | None = None) -> tuple[str, str]:
    ov = _override.get()
    if provider is None and model is None and ov:
        return ov
    return provider or LLM_PROVIDER, model or LLM_MODEL


def last_model_used() -> str:
    """'provider:model' that produced the most recent answer in this request (falls back to config)."""
    used = _used.get()
    if used and used.get("model"):
        return used["model"]
    p, m = resolve()
    return f"{p}:{m}"


def reset_last_model() -> None:
    # A mutable holder: LangChain runs chain steps in copied contexts (thread pool); writing into the
    # same dict makes the model used inside those steps visible to the request that started them.
    _used.set({"model": None})


def is_configured(provider: str | None = None) -> tuple[bool, str]:
    provider = provider or LLM_PROVIDER
    if provider == "gemini":
        key = GEMINI_API_KEY.strip()
        if not key:
            return False, "GEMINI_API_KEY is not set"
        if key.endswith("...") or key in {"AIzaSy...", "changeme", "your-key-here"} or len(key) < 20:
            return False, "GEMINI_API_KEY looks like a placeholder"
        return True, "key present"
    if provider == "openai":
        return (bool(OPENAI_API_KEY), "key present" if OPENAI_API_KEY else "OPENAI_API_KEY is not set")
    if provider == "ollama":
        try:
            r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=1.5)
            return r.ok, f"ollama reachable at {OLLAMA_URL}" if r.ok else f"ollama HTTP {r.status_code}"
        except requests.RequestException:
            return False, f"ollama not reachable at {OLLAMA_URL}"
    if provider == "mock":
        return True, "offline mock provider"
    return False, f"unknown provider '{provider}'"


@lru_cache(maxsize=1)
def _gemini():
    from google import genai
    try:
        from google.genai import types
        return genai.Client(api_key=GEMINI_API_KEY or None,
                            http_options=types.HttpOptions(timeout=int(LLM_DEADLINE_S * 1000)))
    except (TypeError, AttributeError):  # older google-genai without HttpOptions(timeout=)
        return genai.Client(api_key=GEMINI_API_KEY or None)


@lru_cache(maxsize=1)
def _openai():
    from openai import OpenAI
    return OpenAI(api_key=OPENAI_API_KEY or None, timeout=LLM_DEADLINE_S)


def _call(provider, model, system, prompt, temperature, json_mode, timeout=None):
    """Exactly one provider request. Retries and fallbacks live in generate()."""
    global calls_made
    calls_made += 1
    faults.check_llm()
    if provider == "gemini":
        from google.genai import types
        cfg = {"system_instruction": system, "temperature": temperature}
        if json_mode:
            cfg["response_mime_type"] = "application/json"
        resp = _gemini().models.generate_content(model=model, contents=prompt,
                                                 config=types.GenerateContentConfig(**cfg))
        return resp.text or ""
    if provider == "openai":
        kwargs = {"response_format": {"type": "json_object"}} if json_mode else {}
        resp = _openai().chat.completions.create(
            model=model, temperature=temperature,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}], **kwargs)
        return resp.choices[0].message.content or ""
    if provider == "ollama":
        body = {"model": model, "stream": False, "options": {"temperature": temperature},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        if json_mode:
            body["format"] = "json"
        r = requests.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=timeout or LLM_DEADLINE_S)
        r.raise_for_status()
        return r.json()["message"]["content"]
    if provider == "mock":
        return _mock(prompt, json_mode)
    raise ValueError(f"Unknown LLM provider '{provider}'")


def _mock(prompt, json_mode):
    if json_mode:
        return json.dumps({"accuracy": 3, "relevance": 3, "key_points_covered": [True, False],
                           "claims_total": 2, "claims_unsupported": 1, "rationale": "mock judge",
                           "question": "Why was this changed?", "category": "rationale",
                           "reference_answer": "mock", "key_points": ["mock point"]})
    ids = re.findall(r"^\[((?:code|commit|issue|pr|review|doc):[^\]]+)\]", prompt, re.M)
    
    # Simulate LLM Only (no context)
    if not ids:
        return "I am not certain about the history of this code without more information. The authentication logic is not a standard pattern, and without access to the repository's historical context or issue tracker, I cannot definitively explain the architectural decision behind it."
        
    has_history = any(i.startswith("commit:") or i.startswith("issue:") or i.startswith("pr:") for i in ids)
    
    # Simulate Code Only (has code, but no history)
    if not has_history:
        return (f"Based on the provided codebase evidence [{ids[0]}], the authentication logic uses a secure token system and rotates session IDs during login.\n\n"
                "However, looking purely at the source code, there are no comments explaining *why* this specific approach was chosen over standard JWT tokens. To understand the rationale, we would need to review the historical Pull Requests or Issues associated with this file.")
                
    # Simulate Full History (RAG - Code + History)
    history_id = next((i for i in ids if not i.startswith("code:") and not i.startswith("doc:")), ids[0])
    code_id = next((i for i in ids if i.startswith("code:")), ids[-1])
    
    return (f"Based on the retrieved code [{code_id}] and the historical context from [{history_id}], the authentication logic was implemented this way to resolve a critical security vulnerability.\n\n"
            f"According to the discussions in [{history_id}], the team discovered a potential session fixation attack vector. As a result, the maintainers explicitly chose to rotate the session ID on every single login attempt. This architectural decision guarantees that older, potentially compromised session tokens cannot be reused maliciously.")


def generate(system: str, prompt: str, provider: str | None = None, model: str | None = None,
             temperature: float = 0.0, json_mode: bool = False, retries: int | None = None,
             deadline_s: float | None = None) -> str:
    """Call the LLM with one retry budget. Raises LLMError (classified) when it cannot answer."""
    provider, model = resolve(provider, model)
    max_attempts = retries or LLM_MAX_ATTEMPTS
    deadline = time.monotonic() + (deadline_s or LLM_DEADLINE_S)
    if provider != "mock":
        ok, why = is_configured(provider) if provider != "ollama" else (True, "")
        if not ok:
            raise LLMError("LLM_NOT_CONFIGURED", why, model=f"{provider}:{model}")

    candidates = [model] + [m for m in LLM_FALLBACK_MODELS if m != model] if provider == "gemini" else [model]
    attempts, last = 0, None
    for cand in candidates:
        for attempt in range(max_attempts):
            if time.monotonic() >= deadline:
                raise LLMError("LLM_TIMEOUT", str(last or "deadline exceeded"), model=f"{provider}:{cand}",
                               attempts=attempts)
            attempts += 1
            try:
                text = _call(provider, cand, system, prompt, temperature, json_mode,
                             timeout=max(1.0, deadline - time.monotonic()))
                holder = _used.get()
                if holder is None:
                    _used.set({"model": f"{provider}:{cand}"})
                else:
                    holder["model"] = f"{provider}:{cand}"
                return text
            except Exception as e:  # noqa: BLE001 - classified below
                code, retry_after = classify_error(e)
                last = LLMError(code, f"{type(e).__name__}: {e}", retry_after, f"{provider}:{cand}", attempts)
                if code not in RETRYABLE:
                    break  # quota / auth / bad request: retrying the same model cannot help
                pause = min(2 ** attempt, max(0.0, deadline - time.monotonic()))
                if attempt < max_attempts - 1 and pause > 0:
                    time.sleep(pause)
        # only a quota or availability problem is worth trying another model for
        if last and last.code not in ("LLM_QUOTA", "LLM_UNAVAILABLE", "LLM_BAD_REQUEST"):
            break
    raise last or LLMError("LLM_ERROR", "no attempt made", model=f"{provider}:{model}")


def parse_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0)) if m else {}
