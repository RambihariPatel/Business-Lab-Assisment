from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx


async def call_groq_json(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    schema_hint: str,
    max_tokens: int = 2200,
    temperature: float = 0.0,
) -> tuple[dict[str, Any], int, int]:
    """OpenAI-compatible Groq JSON-mode caller with reasoning_effort tuning, json_validate fallback, and 429 Retry-After."""
    delay = 6.0
    last_exc: Exception | None = None
    full_system = f"{system_prompt}\n\nRespond ONLY with valid JSON matching this schema:\n{schema_hint}"
    use_json_mode = True

    for attempt in range(1, 7):
        try:
            req_body: dict[str, Any] = {
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "messages": [
                    {"role": "system", "content": full_system},
                    {"role": "user", "content": user_prompt},
                ],
            }
            if "gpt-oss" in model:
                req_body["reasoning_effort"] = "low"
            if use_json_mode:
                req_body["response_format"] = {"type": "json_object"}
            async with httpx.AsyncClient(timeout=55.0) as client:
                resp = await client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=req_body,
                )
            if resp.status_code == 400 and use_json_mode and "json_validate_failed" in resp.text:
                use_json_mode = False
                continue
            if resp.status_code == 429:
                ra = float(resp.headers.get("retry-after", "0") or 0)
                if attempt < 6:
                    await asyncio.sleep(min(35.0, max(ra + 1.5, delay)))
                    delay = min(25.0, delay * 1.5)
                    continue
            if resp.status_code in {429, 500, 502, 503, 504}:
                raise httpx.HTTPStatusError(
                    f"Groq HTTP {resp.status_code}: {resp.text[:200]}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            body = resp.json()
            raw = body["choices"][0]["message"]["content"] or "{}"
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            parsed = json.loads(match.group(0) if match else raw)
            usage = body.get("usage", {})
            return (
                parsed,
                int(usage.get("prompt_tokens", 0)),
                int(usage.get("completion_tokens", 0)),
            )
        except Exception as exc:
            last_exc = exc
            if attempt < 6:
                await asyncio.sleep(min(25.0, delay))
                delay = min(25.0, delay * 1.5)
    assert last_exc is not None
    raise last_exc
