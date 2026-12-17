"""Ollama REST client, model listing/probing and the information block."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Awaitable, Callable, Optional

import httpx

from .config import Config

log = logging.getLogger("proxy.ollama")

PROBE_PROMPT = "Reply only with: ok"
PROBE_SYSTEM = "Answer as briefly as possible."


class ProxyError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Ollama:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.slots = asyncio.Semaphore(cfg.max_concurrent)
        self._tags = {"ts": 0.0, "models": None, "error": None, "error_code": None}
        self._tags_lock = asyncio.Lock()
        self._show_cache: dict = {}
        self._vision_cache: dict = {}
        self.model_checks: dict = {}
        self._check_lock = asyncio.Lock()
        self._health = {"ts": 0.0, "result": None}

    # ------------------------------------------------------------------ HTTP

    async def request(self, path: str, payload: Optional[dict] = None, timeout: float = 15,
                      base: Optional[str] = None) -> dict:
        """GET (no payload) or POST to the Ollama API (or the image Ollama at base). Failures → ProxyError."""
        base = base or self.cfg.ollama_url
        url = base + path
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await (client.post(url, json=payload) if payload is not None else client.get(url))
        except httpx.TimeoutException:
            raise ProxyError(504, "timeout", f"Ollama timed out after {timeout:.0f}s")
        except httpx.HTTPError as e:
            raise ProxyError(502, "ollama_unreachable", f"Ollama not reachable at {base}: {e}")
        _raise_for_status(resp)
        try:
            return resp.json()
        except ValueError as e:
            raise ProxyError(502, "ollama_error", f"Invalid response from Ollama: {e}")

    async def generate_image(self, prompt: str, width: int, height: int, timeout: float) -> bytes:
        """One image from the image Ollama (IMAGE_OLLAMA_URL): /api/generate returns it base64-encoded in 'image'."""
        import base64
        data = await self.request("/api/generate", {"model": self.cfg.image_model, "prompt": prompt, "stream": False,
                                                    "width": width, "height": height},
                                  timeout=timeout, base=self.cfg.image_ollama_url)
        raw = data.get("image") or (data.get("images") or [None])[0]
        if not raw:
            raise ProxyError(502, "image_failed", data.get("error") or "the image model returned no image")
        try:
            return base64.b64decode(raw, validate=True)
        except ValueError:
            raise ProxyError(502, "image_failed", "the image model returned invalid base64")

    async def server_status(self, base: str) -> dict:
        """Version, installed and loaded models of an Ollama server (for the admin overview)."""
        res: dict = {"url": base, "ok": False}
        try:
            res["version"] = (await self.request("/api/version", timeout=5, base=base)).get("version")
            tags = (await self.request("/api/tags", timeout=10, base=base)).get("models") or []
            ps = (await self.request("/api/ps", timeout=5, base=base)).get("models") or []
        except ProxyError as e:
            res.update(error=e.code, message=e.message)
            return res
        loaded = {m.get("name"): m for m in ps}
        res["models"] = sorted(({
            "name": m.get("name"), "size": m.get("size"), "modified_at": m.get("modified_at"),
            "family": (m.get("details") or {}).get("family") or None,
            "parameter_size": (m.get("details") or {}).get("parameter_size") or None,
            "quantization": (m.get("details") or {}).get("quantization_level") or None,
            "capabilities": m.get("capabilities"),
            "loaded": ({"size_vram": loaded[m.get("name")].get("size_vram"),
                        "expires_at": loaded[m.get("name")].get("expires_at")} if m.get("name") in loaded else None),
        } for m in tags), key=lambda m: m["name"] or "")
        res["ok"] = True
        return res

    async def image_health(self) -> dict:
        """Reachability of the image Ollama and whether it has the image model."""
        try:
            tags = await self.request("/api/tags", timeout=5, base=self.cfg.image_ollama_url)
        except ProxyError as e:
            return {"ok": False, "error": e.message}
        names = [m.get("name") for m in tags.get("models") or []]
        want = self.cfg.image_model if ":" in self.cfg.image_model else self.cfg.image_model + ":latest"
        return {"ok": want in names, **({} if want in names else {"error": f"model {self.cfg.image_model} not found"})}

    def build_payload(self, messages: list[dict], model: str, think: bool = False, json_mode: bool = False,
                      temperature: Optional[float] = None, tools: Optional[list[dict]] = None) -> dict:
        options = {}
        if self.cfg.num_ctx:
            options["num_ctx"] = self.cfg.num_ctx
        if temperature is not None:
            options["temperature"] = temperature
        payload = {"model": model, "messages": messages, "stream": False, "think": think,
                   "keep_alive": self.cfg.keep_alive}
        if options:
            payload["options"] = options
        if json_mode:
            payload["format"] = "json"
        if tools:
            payload["tools"] = tools
        return payload

    async def chat(self, messages: list[dict], model: str, timeout: float, think: bool = False,
                   json_mode: bool = False, temperature: Optional[float] = None,
                   tools: Optional[list[dict]] = None) -> dict:
        """POST /api/chat. Returns the full Ollama response (message, timings, tokens)."""
        log.info("chat: model=%s think=%s json=%s tools=%d messages=%d timeout=%.0fs", model, think, json_mode,
                 len(tools or []), len(messages), timeout)
        data = await self.request("/api/chat", self.build_payload(messages, model, think, json_mode, temperature,
                                                                   tools), timeout)
        if not isinstance(data, dict) or not isinstance(data.get("message"), dict):
            raise ProxyError(502, "ollama_error", f"Unexpected response from Ollama: {str(data)[:300]}")
        if data.get("error"):
            raise ProxyError(502, "ollama_error", f"Ollama: {data['error']}")
        return data

    async def chat_stream(self, messages: list[dict], model: str, timeout: float,
                          on_delta: Callable[[str, str], Awaitable[None]], think: bool = False,
                          json_mode: bool = False, temperature: Optional[float] = None,
                          tools: Optional[list[dict]] = None) -> dict:
        """POST /api/chat with streaming. Calls on_delta("thinking"|"content", text) for every piece and
        returns the same shape as chat(): the final chunk with the assembled message."""
        log.info("chat(stream): model=%s think=%s json=%s tools=%d messages=%d timeout=%.0fs", model, think,
                 json_mode, len(tools or []), len(messages), timeout)
        payload = {**self.build_payload(messages, model, think, json_mode, temperature, tools), "stream": True}
        parts: dict[str, list[str]] = {"thinking": [], "content": []}
        tool_calls: list = []
        final: Optional[dict] = None
        try:
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with client.stream("POST", self.cfg.ollama_url + "/api/chat", json=payload) as resp:
                        if resp.status_code >= 400:
                            await resp.aread()
                            _raise_for_status(resp)
                        async for line in resp.aiter_lines():
                            if not line.strip():
                                continue
                            try:
                                chunk = json.loads(line)
                            except ValueError:
                                raise ProxyError(502, "ollama_error", f"Invalid stream line from Ollama: {line[:200]}")
                            if chunk.get("error"):
                                raise ProxyError(502, "ollama_error", f"Ollama: {chunk['error']}")
                            msg = chunk.get("message") or {}
                            for kind in ("thinking", "content"):
                                if msg.get(kind):
                                    parts[kind].append(msg[kind])
                                    await on_delta(kind, msg[kind])
                            tool_calls += msg.get("tool_calls") or []
                            if chunk.get("done"):
                                final = chunk
                                break
        except (TimeoutError, httpx.TimeoutException):
            raise ProxyError(504, "timeout", f"Ollama timed out after {timeout:.0f}s")
        except httpx.HTTPError as e:
            raise ProxyError(502, "ollama_unreachable", f"Ollama not reachable at {self.cfg.ollama_url}: {e}")
        if final is None:
            raise ProxyError(502, "ollama_error", "Ollama stream ended without a final chunk")
        message = {"role": "assistant", "content": "".join(parts["content"])}
        if parts["thinking"]:
            message["thinking"] = "".join(parts["thinking"])
        if tool_calls:
            message["tool_calls"] = tool_calls
        return {**final, "message": message}

    # ------------------------------------------------------------------ models

    async def _model_details(self, m: dict) -> dict:
        """Details from /api/tags; filled in once from /api/show if incomplete (e.g. MLX models)."""
        d = m.get("details") or {}
        if d.get("family") and d.get("parameter_size"):
            return d
        key = (m.get("name"), m.get("digest"))
        if key not in self._show_cache:
            try:
                self._show_cache[key] = (await self.request("/api/show", {"model": m.get("name")}, 10)).get(
                    "details") or {}
            except ProxyError:
                return d
        return {**d, **{k: v for k, v in self._show_cache[key].items() if v}}

    async def fetch_models(self) -> list[dict]:
        data = await self.request("/api/tags", timeout=10)
        out = []
        for m in data.get("models") or []:
            name = m.get("name") or m.get("model")
            if not name:
                continue
            d = await self._model_details(m)
            label = " ".join(str(x) for x in (d.get("family"), d.get("parameter_size"), d.get("quantization_level"))
                             if x)
            caps = m.get("capabilities")
            out.append({"id": name, "display_name": label or None, "size": m.get("size"),
                        "tools": "tools" in caps if caps else None, "vision": "vision" in caps if caps else None})
        return sorted(out, key=lambda e: e["id"])

    async def models(self, fresh: bool = False) -> tuple[Optional[list[dict]], Optional[dict]]:
        async with self._tags_lock:
            t = self._tags
            if fresh or t["models"] is None or time.time() - t["ts"] > self.cfg.models_list_ttl:
                try:
                    t.update(models=await self.fetch_models(), error=None, error_code=None, ts=time.time())
                except ProxyError as e:
                    if e.code != t["error_code"]:
                        log.warning("cannot load model list from Ollama: %s", e.message)
                    t.update(models=None, error=e.message, error_code=e.code, ts=time.time())
            err = {"code": t["error_code"], "message": t["error"]} if t["error"] else None
            return t["models"], err

    async def model_entries(self, fresh: bool = False) -> tuple[list[dict], str, Optional[dict]]:
        listed, error = await self.models(fresh)
        if self.cfg.allowed_models:
            known = {m["id"]: m for m in listed or []}
            entries = [known.get(m) or {"id": m, "display_name": None, "size": None, "tools": None, "vision": None}
                       for m in self.cfg.allowed_models]
            return entries, "allowed_models", error
        entries = list(listed or [])
        if self.cfg.default_model not in [e["id"] for e in entries]:
            entries.insert(0, {"id": self.cfg.default_model, "display_name": None, "size": None, "tools": None,
                               "vision": None})
        return entries, ("ollama" if listed is not None else "config"), error

    async def supports_vision(self, model: str) -> Optional[bool]:
        """Can the model read images? From the cached model list, else /api/show (cached); None = unknown."""
        listed, _ = await self.models()
        entry = next((e for e in listed or [] if e["id"] == model), None)
        if entry and entry.get("vision") is not None:
            return entry["vision"]
        if model not in self._vision_cache:
            try:
                caps = (await self.request("/api/show", {"model": model}, 10)).get("capabilities")
            except ProxyError:
                return None
            self._vision_cache[model] = "vision" in caps if isinstance(caps, list) and caps else None
        return self._vision_cache[model]

    async def probe(self, model: str) -> dict:
        """Tiny request: does the model load and answer? Waits for a free slot instead of refusing."""
        async with self.slots:
            try:
                await self.chat([{"role": "system", "content": PROBE_SYSTEM},
                                 {"role": "user", "content": PROBE_PROMPT}], model, 300)
                return {"available": True, "checked_at": time.time()}
            except ProxyError as e:
                return {"available": False, "checked_at": time.time(), "error": e.message[:300]}

    async def check_models(self, fresh: bool = False) -> None:
        async with self._check_lock:
            for e in (await self.model_entries())[0]:
                c = self.model_checks.get(e["id"])
                if fresh or not c or time.time() - c["checked_at"] > self.cfg.model_check_ttl:
                    self.model_checks[e["id"]] = await self.probe(e["id"])

    async def health(self, fresh: bool = False) -> dict:
        now = time.time()
        if fresh or not self._health["result"] or now - self._health["ts"] > 60:
            res = {"ok": False, "url": self.cfg.ollama_url}
            try:
                res["version"] = (await self.request("/api/version", timeout=5)).get("version")
                models = [m["id"] for m in await self.fetch_models()]
                res["running"] = [m.get("name") for m in
                                  ((await self.request("/api/ps", timeout=5)).get("models") or [])]
                res["models"] = len(models)
                if self.cfg.default_model not in models:
                    res.update(error="default_model_missing",
                               message=f"default model {self.cfg.default_model} is not installed")
                else:
                    res["ok"] = True
            except ProxyError as e:
                res.update(error=e.code, message=e.message)
            self._health.update(ts=now, result=res)
        return {**self._health["result"], "checked_at": self._health["ts"]}


def _raise_for_status(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    try:
        msg = str(resp.json().get("error") or "")
    except ValueError:
        msg = ""
    msg = msg or f"HTTP {resp.status_code}"
    if resp.status_code == 404:
        raise ProxyError(400, "model_not_found", f"Ollama: {msg}")
    if resp.status_code == 400:
        raise ProxyError(400, "ollama_bad_request", f"Ollama: {msg}")
    raise ProxyError(502, "ollama_error", f"Ollama error (HTTP {resp.status_code}): {msg}")


def _ms(ns) -> Optional[int]:
    return round(ns / 1e6) if isinstance(ns, (int, float)) else None


def _sum(metas: list[dict], key: str) -> Optional[int]:
    vals = [m.get(key) for m in metas if isinstance(m.get(key), (int, float))]
    return _ms(sum(vals)) if vals else None


def build_information(metas: list[dict], model: str, duration_ms: int) -> dict:
    """Duration, model and token usage summed over all Ollama calls of one request."""
    tokens = {"input": sum(int(m.get("prompt_eval_count") or 0) for m in metas),
              "output": sum(int(m.get("eval_count") or 0) for m in metas)}
    tokens["total"] = tokens["input"] + tokens["output"]
    eval_ns = sum(m.get("eval_duration") or 0 for m in metas)
    last = metas[-1] if metas else {}
    used = []
    for m in metas:
        name = m.get("model") or model
        if name not in used:
            used.append(name)
    info = {
        "model": model,
        "models_used": used or [model],
        "duration_ms": duration_ms,
        "ollama_duration_ms": _sum(metas, "total_duration"),
        "load_duration_ms": _sum(metas, "load_duration"),
        "prompt_eval_ms": _sum(metas, "prompt_eval_duration"),
        "eval_ms": _sum(metas, "eval_duration"),
        "tokens": tokens,
        "tokens_per_second": round(tokens["output"] / (eval_ns / 1e9), 1) if eval_ns else None,
        "stop_reason": last.get("done_reason"),
        "ollama_calls": len(metas),
    }
    # thinking of every call (one per tool round), not only of the last one
    thoughts = [t for m in metas if (t := (m.get("message") or {}).get("thinking"))]
    if thoughts:
        info["thinking"] = "\n\n---\n\n".join(thoughts)
    return info
