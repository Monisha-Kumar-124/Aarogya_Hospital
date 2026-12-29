"""Async Ollama client for Qwen3-4B with connection pooling, keep_alive, and think=false."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            base_url=settings.ollama_base_url,
            limits=httpx.Limits(max_keepalive_connections=8, max_connections=16),
            timeout=httpx.Timeout(30.0, connect=5.0),
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
        _client = None


def strip_thinking(text: str) -> str:
    return _THINK_RE.sub("", text or "").strip()


async def chat_completion(
    messages: list[dict[str, str]],
    temperature: float = 0.1,
    json_mode: bool = False,
    timeout: float | None = None,
    num_predict: int = 160,
    num_ctx: int = 1536,
    model: str | None = None,
) -> dict[str, Any]:
    target_model = (model or settings.ollama_model).strip()
    eff_timeout = float(timeout if timeout is not None else settings.ollama_admin_timeout)
    payload: dict[str, Any] = {
        "model": target_model,
        "messages": messages,
        "stream": False,
        "think": False,
        "keep_alive": _parse_keep_alive(settings.ollama_keep_alive),
        "options": {
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "num_thread": settings.ollama_num_threads,
        },
    }
    if json_mode:
        payload["format"] = "json"

    client = _get_client()
    resp = await client.post("/api/chat", json=payload, timeout=eff_timeout)
    resp.raise_for_status()
    data = resp.json()
    raw_content = data.get("message", {}).get("content", "")
    content = strip_thinking(raw_content)
    return {
        "content": content,
        "model": data.get("model", target_model),
        "eval_count": data.get("eval_count", 0),
        "load_duration_ms": round(data.get("load_duration", 0) / 1_000_000, 1),
        "prompt_eval_duration_ms": round(data.get("prompt_eval_duration", 0) / 1_000_000, 1),
        "eval_duration_ms": round(data.get("eval_duration", 0) / 1_000_000, 1),
        "total_duration_ms": round(data.get("total_duration", 0) / 1_000_000, 1),
    }


def _parse_keep_alive(val: str | int) -> str | int:
    s = str(val).strip()
    if s == "-1":
        return -1
    if s.isdigit():
        return int(s)
    return s


def _has_balanced_json_object(text: str) -> bool:
    """Returns True as soon as a complete top-level JSON object appears in streamed output."""
    s = strip_thinking(text).strip()
    start = s.find("{")
    if start < 0:
        return False
    depth = 0
    in_str = False
    esc = False
    for ch in s[start:]:
        if esc:
            esc = False
            continue
        if ch == "\\" and in_str:
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return True
    return False


async def chat_completion_stream(
    messages: list[dict[str, str]],
    temperature: float = 0.1,
    json_mode: bool = False,
    timeout: float | None = None,
    num_predict: int | None = None,
    num_ctx: int | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Streaming Ollama completion that early-exits as soon as a balanced JSON object completes."""
    t0 = time.perf_counter()
    target_model = (model or settings.ollama_model).strip()
    eff_timeout = float(timeout if timeout is not None else settings.ollama_ivr_timeout)
    eff_predict = int(num_predict if num_predict is not None else settings.ollama_ivr_num_predict)
    eff_ctx = int(num_ctx if num_ctx is not None else settings.ollama_ivr_num_ctx)
    payload: dict[str, Any] = {
        "model": target_model,
        "messages": messages,
        "stream": True,
        "think": False,
        "keep_alive": _parse_keep_alive(settings.ollama_keep_alive),
        "options": {
            "temperature": temperature,
            "num_ctx": eff_ctx,
            "num_predict": eff_predict,
            "num_thread": settings.ollama_num_threads,
        },
    }
    if json_mode:
        payload["format"] = "json"

    client = _get_client()
    chunks: list[str] = []
    eval_count = 0
    load_ms = 0.0
    model_name = target_model
    async with client.stream("POST", "/api/chat", json=payload, timeout=eff_timeout) as resp:
        resp.raise_for_status()
        async for line in resp.aiter_lines():
            if not line:
                continue
            try:
                data = json.loads(line)
            except Exception:
                continue
            model_name = data.get("model", model_name)
            delta = (data.get("message") or {}).get("content", "")
            if delta:
                chunks.append(delta)
                if json_mode and "}" in delta and _has_balanced_json_object("".join(chunks)):
                    eval_count += len(chunks)
                    break
            if data.get("done"):
                eval_count = data.get("eval_count", len(chunks))
                load_ms = round(data.get("load_duration", 0) / 1_000_000, 1)
                break

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "content": strip_thinking("".join(chunks)),
        "model": model_name,
        "eval_count": eval_count,
        "load_duration_ms": load_ms,
        "total_duration_ms": elapsed_ms,
    }


def _salvage_truncated_json(cleaned: str) -> dict[str, Any] | None:
    """Safely salvage truncated JSON only when intent and action were cleanly emitted."""
    if not cleaned.lstrip().startswith("{"):
        return None
    intent_m = re.search(r'"intent"\s*:\s*"([A-Z_]{2,40})"', cleaned)
    action_m = re.search(r'"action"\s*:\s*"([A-Z_]{2,40})"', cleaned)
    if not intent_m or not action_m:
        return None
    out: dict[str, Any] = {
        "intent": intent_m.group(1),
        "action": action_m.group(1),
        "slots": {},
    }
    lang_m = re.search(r'"language"\s*:\s*"(en|ta|en-ta)"', cleaned)
    if lang_m:
        out["language"] = lang_m.group(1)
    # Only include slots if a complete flat object was cleanly closed before truncation
    slots_m = re.search(r'"slots"\s*:\s*(\{[^{}]*\})', cleaned)
    if slots_m:
        try:
            slots_obj = json.loads(slots_m.group(1))
            if isinstance(slots_obj, dict):
                out["slots"] = slots_obj
        except Exception:
            pass
    # Salvage reply only if closed cleanly or safely strip trailing incomplete escape/punctuation
    reply_full = re.search(r'"reply"\s*:\s*"((?:[^"\\]|\\.)*)"', cleaned)
    if reply_full:
        try:
            out["reply"] = json.loads(f'"{reply_full.group(1)}"')
        except Exception:
            pass
    return out


def parse_json_safe(text: str) -> dict[str, Any] | None:
    cleaned = strip_thinking(text).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except Exception:
                pass
    return _salvage_truncated_json(cleaned)


async def warmup_ollama(model: str | None = None) -> dict[str, Any]:
    """Warm-up call with 120s timeout so the model loads once and stays pinned in memory."""
    target_model = (model or settings.ollama_model).strip()
    t0 = time.perf_counter()
    try:
        res = await chat_completion(
            [{"role": "user", "content": "ok"}],
            temperature=0.0,
            timeout=120.0,
            num_predict=2,
            num_ctx=settings.ollama_ivr_num_ctx,
            model=target_model,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        logger.info("Ollama model '%s' warmed up in %.1f ms (pinned keep_alive=%s).", target_model, elapsed_ms, settings.ollama_keep_alive)
        return {"ok": True, "model": target_model, "elapsed_ms": elapsed_ms, "load_duration_ms": res.get("load_duration_ms", 0.0)}
    except Exception as exc:
        logger.warning("Ollama warm-up failed for '%s': %s", target_model, exc)
        return {"ok": False, "model": target_model, "error": str(exc)}


async def ollama_health() -> dict[str, Any]:
    try:
        client = _get_client()
        r = await client.get("/api/tags", timeout=4.0)
        r.raise_for_status()
        models = [m.get("name") for m in r.json().get("models", [])]
        ready = any(settings.ollama_model in (m or "") for m in models)
        return {"reachable": True, "configuredModel": settings.ollama_model, "availableModels": models, "modelReady": ready}
    except Exception as exc:
        return {"reachable": False, "configuredModel": settings.ollama_model, "modelReady": False, "error": str(exc)}
