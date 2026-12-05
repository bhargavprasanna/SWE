"""Groq access through LangChain (ChatGroq).

Design rules
* The API key is read only from the backend environment.
* Every LLM call is optional: if Groq is not configured or fails, callers receive
  ``None`` and use a deterministic fallback, so the platform never breaks.
* Only schema metadata and aggregate numbers are ever put in prompts - never
  customer names, emails or phone numbers.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Optional, Type

from pydantic import BaseModel

from .settings import env

log = logging.getLogger("churn.llm")
_lock = threading.Lock()
_override: Any = None          # tests inject a fake chat model here
_cache: dict[str, Any] = {}    # response cache keyed by prompt
_last_error: Optional[str] = None


def groq_configured() -> bool:
    return _override is not None or bool(env("GROQ_API_KEY"))


def model_name() -> str:
    return env("GROQ_MODEL", "openai/gpt-oss-120b")


def last_error() -> Optional[str]:
    return _last_error


def set_llm_override(llm: Any) -> None:
    """Inject a LangChain chat model (used by tests)."""
    global _override
    _override = llm
    _cache.clear()


def get_llm(model: Optional[str] = None):
    """Return a ChatGroq instance (or the test override). Never cached when the key is absent."""
    if _override is not None:
        return _override
    key = env("GROQ_API_KEY")
    if not key:
        return None
    name = model or model_name()
    with _lock:
        if name not in _cache:
            from langchain_groq import ChatGroq
            _cache[name] = ChatGroq(
                model=name,
                api_key=key,
                temperature=float(env("GROQ_TEMPERATURE", "0") or 0),
                max_retries=2,
                timeout=45,
            )
        return _cache[name]


def _fallback_model() -> Optional[str]:
    fb = env("GROQ_FALLBACK_MODEL", "llama-3.3-70b-versatile")
    return fb if fb and fb != model_name() else None


def _text(content: Any) -> str:
    if isinstance(content, list):
        content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content).strip()


def invoke_text(prompt: str, system: str = "You are a careful analytics assistant.") -> Optional[str]:
    """One chat completion. Returns None when the LLM is unavailable."""
    global _last_error
    key = ("t", system, prompt)
    if key in _cache:
        return _cache[key]
    models = [None] + ([_fallback_model()] if _override is None and _fallback_model() else [])
    for m in models:
        llm = get_llm(m)
        if llm is None:
            return None
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            out = _text(llm.invoke([SystemMessage(content=system), HumanMessage(content=prompt)]).content)
            if out:
                _cache[key] = out
                _last_error = None
                return out
        except Exception as exc:  # network, rate limit, bad model name ...
            _last_error = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("Groq call failed (%s): %s", m or model_name(), _last_error)
            time.sleep(0.3)
    return None


def _extract_json(txt: str) -> Optional[dict]:
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt.strip(), flags=re.I)
    try:
        return json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
    except Exception:
        return None


def invoke_structured(prompt: str, schema: Type[BaseModel],
                      system: str = "You are a careful analytics assistant.") -> Optional[BaseModel]:
    """Ask Groq for output matching a Pydantic schema (LangChain structured output).

    Falls back to plain-JSON parsing, then to ``None``.
    """
    global _last_error
    llm = get_llm()
    if llm is None:
        return None
    from langchain_core.messages import HumanMessage, SystemMessage
    msgs = [SystemMessage(content=system), HumanMessage(content=prompt)]
    try:
        res = llm.with_structured_output(schema).invoke(msgs)
        if isinstance(res, schema):
            return res
        if isinstance(res, dict):
            return schema.model_validate(res)
    except Exception as exc:
        _last_error = f"{type(exc).__name__}: {exc}"[:300]
        log.info("Structured output unavailable, trying plain JSON: %s", _last_error)
    txt = invoke_text(prompt + "\nReturn ONLY one valid JSON object, no prose.", system)
    data = _extract_json(txt) if txt else None
    if data is None:
        return None
    try:
        return schema.model_validate(data)
    except Exception as exc:
        _last_error = f"ValidationError: {exc}"[:300]
        return None


def status() -> dict:
    return {
        "provider": "Groq" if groq_configured() else None,
        "configured": groq_configured(),
        "model": model_name() if groq_configured() else None,
        "fallback_model": _fallback_model(),
        "workflow_engine": "LangGraph",
        "framework": "LangChain (langchain-groq ChatGroq)",
        "last_error": _last_error,
        "note": "Without GROQ_API_KEY the platform keeps working with deterministic fallbacks.",
    }
