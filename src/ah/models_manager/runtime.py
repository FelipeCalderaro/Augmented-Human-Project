"""llama-server router (6.14), owned by ah-core rather than ah-ui: the router reads presets.ini only at
start, so whoever rewrites presets (the model manager, MM-07) must be able to restart it.
A Windows job object kills it with ah-core, so a crash never leaves a model holding VRAM.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import secrets
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import aiohttp
from loguru import logger

from ah.agent.llm_client import LlamaClient
from ah.config import ROOT, Config, env_file
from ah.models_manager import manager

EXE = ROOT / "runtime" / "llama" / "llama-server.exe"


def make_runtime(cfg: Config, log_dir: Path) -> "LlamaRuntime | LMStudioRuntime | OpenRouterRuntime":
    if cfg.llm.backend == "openrouter":
        return OpenRouterRuntime(cfg)
    return LMStudioRuntime(cfg) if cfg.llm.backend == "lmstudio" else LlamaRuntime(cfg, log_dir)


class LlamaRuntime:
    kind = "llama"

    @property
    def model(self) -> str:
        return self.cfg.llm.primary_model

    def __init__(self, cfg: Config, log_dir: Path):
        self.cfg = cfg
        self.api_key = secrets.token_urlsafe(24)  # SEC-02: other local software can't drive the model
        self.client = LlamaClient(cfg.llm.url, self.api_key)
        self.log_dir = log_dir
        self.proc: subprocess.Popen | None = None
        self.port = cfg.llm.url.rsplit(":", 1)[1].rstrip("/")

    async def start(self) -> None:
        if not EXE.exists():
            raise RuntimeError(f"{EXE} missing: run deploy\\fetch-runtime.ps1")
        models = await asyncio.to_thread(manager.scan, self.cfg)
        presets = manager.write_presets(self.cfg, models)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        log = open(self.log_dir / "llama-server.log", "ab")
        self.proc = subprocess.Popen(
            [str(EXE), "--host", "127.0.0.1", "--port", self.port, "--models-preset", str(presets),
             "--models-max", "2", "--no-models-autoload", "--no-webui", "--api-key", self.api_key],
            stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        _kill_with_parent(self.proc)
        for _ in range(100):
            try:
                await self.client.get("/health")
                logger.info("llama-server router up (pid {})", self.proc.pid)
                return
            except Exception:
                if self.proc.poll() is not None:
                    raise RuntimeError(f"llama-server exited ({self.proc.returncode}), see llama-server.log")
                await asyncio.sleep(0.1)
        raise TimeoutError("llama-server did not come up")

    async def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            await asyncio.to_thread(self.proc.wait, 10)

    async def restart(self) -> None:
        await self.stop()
        await self.start()

    async def status(self) -> dict[str, str]:
        data = (await self.client.get("/models")).get("data", [])
        return {m["id"]: m.get("status", {}).get("value", "?") for m in data}

    async def ensure_loaded(self, model: str, timeout_s: float = 180) -> None:
        """Loads `model`, unloading any other resident model except the worker (LLM-03)."""
        st = await self.status()
        if model not in st:
            raise RuntimeError(f"model {model!r} not in presets; known: {list(st)}")
        for other, s in st.items():
            if other != model and s == "loaded" and other != self.cfg.llm.worker_model.lower():
                await self.client.post("/models/unload", {"model": other})
        if st[model] != "loaded":
            t0 = time.monotonic()
            await self.client.post("/models/load", {"model": model})
            while (await self.status()).get(model) != "loaded":
                if time.monotonic() - t0 > timeout_s:
                    raise TimeoutError(f"{model} did not load in {timeout_s} s")
                await asyncio.sleep(0.25)
            logger.info("{} loaded in {:.1f} s", model, time.monotonic() - t0)

    async def models(self) -> list[dict]:
        models = await asyncio.to_thread(manager.scan, self.cfg)
        try:  # the list never depends on the router being up: it's how you pick a model that works
            resident = {m for m, s in (await self.status()).items() if s == "loaded"}
        except Exception:
            resident = set()
        for m in models:
            m["resident"] = m["id"] in resident
            m.pop("kv", None)
        return models


class LMStudioRuntime:
    """An LM Studio server the user runs (and keeps running): ah-core never starts or stops it, and never
    unloads models it didn't load, since LM Studio may serve other apps too. Chat goes through its
    OpenAI-compatible endpoint; listing and loading through its REST API (LM Studio 0.4+). If the server
    requires authentication, the token is LMSTUDIO_API_KEY in the environment or `.env`."""

    kind = "lmstudio"

    def __init__(self, cfg: Config):
        self.cfg = cfg
        key = os.environ.get("LMSTUDIO_API_KEY") or env_file().get("LMSTUDIO_API_KEY", "")
        self.client = LlamaClient(cfg.llm.lmstudio_url, key)

    @property
    def model(self) -> str:
        return self.cfg.llm.lmstudio_model

    async def _list(self) -> list[dict]:
        try:
            return (await self.client.get("/api/v1/models")).get("models", [])
        except aiohttp.ClientResponseError as e:
            if e.status == 401:
                raise RuntimeError("LM Studio requires an API token: create one in LM Studio (Developer → Server "
                                   "Settings → Manage Tokens) and put LMSTUDIO_API_KEY=your-token in .env") from e
            raise
        except aiohttp.ClientConnectionError as e:
            raise RuntimeError(f"LM Studio isn't answering at {self.cfg.llm.lmstudio_url}: start its server "
                               "(Developer tab, or `lms server start`) and check the port") from e

    async def start(self) -> None:
        n = len(await self._list())
        logger.info("LM Studio at {}: {} models", self.cfg.llm.lmstudio_url, n)

    async def stop(self) -> None:  # not ours to stop
        pass

    async def restart(self) -> None:
        pass

    async def status(self) -> dict[str, str]:
        return {m["key"]: "loaded" if m.get("loaded_instances") else "unloaded"
                for m in await self._list() if m.get("type") == "llm"}

    async def ensure_loaded(self, model: str, timeout_s: float = 180) -> None:
        st = await self.status()
        if model not in st:
            raise RuntimeError(f"LM Studio has no model {model!r}; it has: {', '.join(st) or 'none'}")
        if st[model] == "loaded":
            return
        t0 = time.monotonic()
        await asyncio.wait_for(self.client.post("/api/v1/models/load", {
            "model": model, "context_length": self.cfg.llm.primary_ctx, "flash_attention": True}), timeout_s)
        logger.info("LM Studio loaded {} in {:.1f} s", model, time.monotonic() - t0)

    async def models(self) -> list[dict]:
        """Shaped like manager.scan() for the Models tab. # ponytail: the VRAM figure is file size + 1 GB;
        LM Studio doesn't expose the layer/KV shape that manager.fit() needs."""
        out = []
        for m in await self._list():
            if m.get("type") != "llm":
                continue
            size = m.get("size_bytes", 0) / 1e9
            need = size + 1.0
            out.append({
                "id": m["key"], "name": m.get("display_name") or m["key"], "arch": m.get("architecture") or "?",
                "quant": (m.get("quantization") or {}).get("name") or "?", "size_gb": round(size, 2),
                "vram_gb": round(need, 2), "context_length": m.get("max_context_length", 0),
                "fit": "Fits Game" if need <= 10 else "Fits Desk" if need <= 22 else "Too large",
                "supported": True, "tools_ok": True, "label": None, "resident": bool(m.get("loaded_instances"))})
        return out


class OpenRouterRuntime:
    """Hosted models through openrouter.ai (OPENROUTER_API_KEY in .env), on the same OpenAI-compatible chat API.
    Nothing to start or load: "loading" a model checks it exists and calls tools. Every request's cost comes back
    in its usage (usage.include) and goes to the budget; the core falls back to a local runtime when it fails or
    a spending limit is reached (main.Core.fall_back)."""

    kind = "openrouter"

    def __init__(self, cfg: Config):
        self.cfg = cfg
        key = os.environ.get("OPENROUTER_API_KEY") or env_file().get("OPENROUTER_API_KEY", "")
        self.client = LlamaClient(cfg.llm.openrouter_url, key, name="OpenRouter", headers={"X-Title": "Augmented Human"})
        self.has_key = bool(key)
        self.catalog: dict[str, dict] = {}
        self.vision = False  # the chosen model reads images (documents.has_vision)

    @property
    def model(self) -> str:
        return self.cfg.llm.openrouter_model

    async def _catalog(self) -> dict[str, dict]:
        if not self.catalog:
            try:
                data = (await self.client.get("/v1/models", timeout=20)).get("data", [])
            except aiohttp.ClientConnectionError as e:
                raise RuntimeError("OpenRouter isn't reachable from this network") from e
            self.catalog = {m["id"]: m for m in data}
        return self.catalog

    async def start(self) -> None:
        if not self.has_key:
            raise RuntimeError("No OpenRouter key: add OPENROUTER_API_KEY in Settings → Models → OpenRouter")
        logger.info("OpenRouter: {} models", len(await self._catalog()))

    async def stop(self) -> None:
        pass

    async def restart(self) -> None:
        pass

    async def status(self) -> dict[str, str]:
        return {self.model: "loaded"}

    async def ensure_loaded(self, model: str, timeout_s: float = 180) -> None:
        m = (await self._catalog()).get(model)
        if not m:
            raise RuntimeError(f"OpenRouter has no model {model!r}")
        if "tools" not in (m.get("supported_parameters") or []):
            raise RuntimeError(f"{model} can't call tools, and the agent needs them: pick another")
        self.vision = "image" in ((m.get("architecture") or {}).get("input_modalities") or [])

    async def account(self) -> dict:
        """The key's credit and limits (GET /v1/key): usage so far, the limit, free-tier, rate limit."""
        return (await self.client.get("/v1/key", timeout=10)).get("data", {})

    async def models(self) -> list[dict]:
        """The tool-calling, text-out models, shaped like manager.scan() for the Models tab; free ones first."""
        out = []
        for m in (await self._catalog()).values():
            arch = m.get("architecture") or {}
            if "tools" not in (m.get("supported_parameters") or []) or "text" not in (arch.get("output_modalities") or ["text"]):
                continue
            p = m.get("pricing") or {}
            pin, pout = (float(p.get(k) or 0) * 1e6 for k in ("prompt", "completion"))  # $ per million tokens
            free = m["id"].endswith(":free") or (pin == 0 and pout == 0)
            varies = pin < 0 or pout < 0  # openrouter/auto: priced per request by the model it picks
            pin, pout = (max(0.0, pin), max(0.0, pout)) if not varies else (999.0, 999.0)  # sorts last
            out.append({"id": m["id"], "name": m.get("name") or m["id"], "arch": "hosted", "quant": "",
                        "size_gb": 0, "vram_gb": 0, "context_length": m.get("context_length") or 0,
                        "fit": "Hosted", "supported": True, "tools_ok": True, "resident": m["id"] == self.model,
                        "free": free, "price_in": round(pin, 3), "price_out": round(pout, 3),
                        "vision": "image" in (arch.get("input_modalities") or []),
                        "label": "free" if free else "price varies" if varies else f"${pin:g} in · ${pout:g} out per M"})
        return sorted(out, key=lambda m: (not m["free"], m["price_in"] + m["price_out"], m["id"]))


def _kill_with_parent(proc: subprocess.Popen) -> None:
    if sys.platform != "win32":
        return

    class LIMIT(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("Basic", LIMIT), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.windll.kernel32
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    info = EXTENDED()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
    k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(proc._handle))
    _JOBS.append(job)  # the handle must live as long as ah-core; closing it kills the child


_JOBS: list = []
