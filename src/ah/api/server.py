"""ah-core local API on 127.0.0.1:8766 (7.2). Bearer token on every route (SEC-02)."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from collections import deque
from pathlib import Path

from aiohttp import web
from loguru import logger

from ah import config
from ah import persona as persona_store
from ah.models_manager import manager

ROUTES = web.RouteTableDef()


class Events:
    """Fan-out for GET /api/events (downloads, profile switches, health, errors)."""

    def __init__(self):
        self.queues: set[asyncio.Queue] = set()

    def publish(self, kind: str, **data) -> None:
        for q in self.queues:
            q.put_nowait({"type": kind, "ts": time.time(), **data})


@web.middleware
async def cors_and_auth(request: web.Request, handler):
    if request.method == "OPTIONS":
        resp = web.Response()
    else:
        token = request.app["token"]
        got = request.headers.get("Authorization", "").removeprefix(
            "Bearer "
        ) or request.query.get("token", "")
        if not hmac.compare_digest(got.encode(), token.encode()):
            resp = web.json_response({"error": "unauthorized"}, status=401)
        else:
            try:
                resp = await handler(request)
            except web.HTTPException as e:
                resp = web.json_response({"error": e.reason}, status=e.status)
            except Exception as e:
                logger.exception("API {} {}", request.method, request.path)
                resp = web.json_response({"error": str(e)}, status=500)
    # The webview's origin differs from 127.0.0.1:8766; the token is what protects the API.
    if not resp.prepared:
        resp.headers["Access-Control-Allow-Origin"] = request.headers.get("Origin", "*")
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = (
            "GET, POST, PUT, PATCH, DELETE, OPTIONS"
        )
    return resp


@ROUTES.get("/health")
async def health(request: web.Request):
    core = request.app["core"]
    return web.json_response(
        {
            "ok": True,
            "voice": core.voice_joined(),
            "model": core.runtime.model,
            "backend": core.runtime.kind,
            "language": core.cfg.general.language,
            "llm": core.llm_status,
            "tts": core.voice.engines.describe() if core.voice else None,
            "persona": {"id": core.persona.id, "name": core.persona.name, "color": core.persona.color},
            "discord": core.discord.info() if core.discord else None,
        }
    )


@ROUTES.get("/metrics")
async def metrics(request: web.Request):
    cfg = request.app["core"].cfg
    f = (
        Path(os.path.expandvars(cfg.general.data_dir))
        / "metrics"
        / f"turns-{time.strftime('%Y-%m-%d')}.jsonl"
    )
    lines = deque(f.open(encoding="utf-8"), maxlen=100) if f.exists() else []
    return web.json_response([json.loads(l) for l in lines])


@ROUTES.post("/api/livekit/token")
async def livekit_token(request: web.Request):
    from ah.voice.session import DESK_IDENTITY, mint_token

    core = request.app["core"]
    cfg = core.cfg
    return web.json_response(
        {
            "url": cfg.livekit.url,
            "room": cfg.livekit.room,
            "token": mint_token(
                core.lk_key, core.lk_secret, cfg.livekit.room, DESK_IDENTITY, cfg.general.user_name or "User"
            ),
        }
    )


@ROUTES.get("/api/events")
async def events(request: web.Request):
    resp = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Access-Control-Allow-Origin": request.headers.get("Origin", "*"),
        }
    )
    await resp.prepare(request)
    q: asyncio.Queue = asyncio.Queue()
    bus: Events = request.app["events"]
    bus.queues.add(q)
    try:
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=15)
                await resp.write(f"data: {json.dumps(ev)}\n\n".encode())
            except asyncio.TimeoutError:
                await resp.write(b": keepalive\n\n")
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        bus.queues.discard(q)
    return resp


@ROUTES.get("/api/settings")
async def get_settings(request: web.Request):
    return web.json_response(request.app["core"].cfg.model_dump())


@ROUTES.patch("/api/settings")
async def patch_settings(request: web.Request):
    core = request.app["core"]
    patch = await request.json()
    raw = core.cfg.model_dump()
    for section, values in patch.items():
        if section not in raw or not isinstance(values, dict):
            raise web.HTTPBadRequest(reason=f"unknown section {section!r}")
        raw[section].update(values)
    core.cfg = config.Config.model_validate(
        raw
    )  # validation error -> 500 with the message
    config.save(core.cfg)
    core.apply_settings()
    request.app["events"].publish("settings_changed", sections=list(patch))
    return web.json_response(core.cfg.model_dump())


@ROUTES.get("/api/models")
async def list_models(request: web.Request):
    core = request.app["core"]
    error = ""
    try:
        models = await core.runtime.models()
    except Exception as e:  # LM Studio down or a missing token: say so in the Models tab
        models, error = [], str(e)
    return web.json_response({
        "backend": core.runtime.kind, "lmstudio_url": core.cfg.llm.lmstudio_url, "error": error,
        "models": models,
        "profiles": {"desk": core.runtime.model, "game": core.runtime.model, "worker": core.cfg.llm.worker_model},
    })


@ROUTES.put("/api/llm/backend")
async def set_backend(request: web.Request):
    body = await request.json()
    backend = body.get("backend")
    if backend not in ("llama", "lmstudio"):
        raise web.HTTPBadRequest(reason="backend must be llama or lmstudio")
    try:
        await request.app["core"].set_backend(backend, body.get("lmstudio_url") or None)
    except Exception as e:  # nothing changed: the old backend keeps serving
        raise web.HTTPBadGateway(reason=str(e))
    return web.json_response({"ok": True, "backend": backend})


@ROUTES.put("/api/profiles/{profile:desk|game}")
async def assign(request: web.Request):
    """MM-07. One primary serves both profiles (Section 5), so assigning either sets the primary."""
    core = request.app["core"]
    body = await request.json()
    models = {m["id"]: m for m in await core.runtime.models()}
    wanted = str(body.get("model", ""))
    m = models.get(wanted) or models.get(wanted.lower())
    if not m:
        raise web.HTTPNotFound(reason="unknown model")
    if not m["tools_ok"] and not body.get("override"):
        raise web.HTTPConflict(
            reason="chat only, not for tools (MM-06); pass override to assign anyway"
        )
    llm = core.cfg.llm.model_copy(
        update={k: body[k] for k in ("primary_ctx", "kv_cache") if k in body}
    )
    if core.runtime.kind == "lmstudio":
        llm.lmstudio_model = m["id"]
    else:
        llm.primary_model = m["id"]
    core.cfg = core.cfg.model_copy(update={"llm": llm})
    config.save(core.cfg)
    await core.switch_model(m["id"])
    return web.json_response({"ok": True, "model": m["id"]})


@ROUTES.get("/api/mcp")
async def mcp_status(request: web.Request):
    core = request.app["core"]
    from ah.agent.mcp_hub import CONFIG

    return web.json_response({"config": str(CONFIG), "exists": CONFIG.exists(),
                              "servers": core.hub.status() if core.hub else []})


@ROUTES.post("/api/mcp/reload")
async def mcp_reload(request: web.Request):
    return web.json_response({"servers": await request.app["core"].reload_mcp()})


@ROUTES.post("/api/mcp/validate")
async def mcp_validate(request: web.Request):
    """Pings each server; the ones that don't answer are reconnected."""
    core = request.app["core"]
    if not core.hub:
        return web.json_response({"servers": []})
    servers = await core.hub.validate()
    core.events.publish("mcp", servers=servers)
    return web.json_response({"servers": servers})


@ROUTES.post("/api/control")
async def control(request: web.Request):
    """Tray and hotkeys (SUP-03/04) when they don't go through the room: mute, unmute, stop, new_conversation."""
    cmd = (await request.json()).get("cmd", "")
    return web.json_response(await request.app["core"].control(cmd))


@ROUTES.post("/api/chat")
async def chat(request: web.Request):
    """UI text box channel: streams the reply as SSE `data:` lines."""
    core = request.app["core"]
    text = str((await request.json()).get("text", "")).strip()
    if not text:
        raise web.HTTPBadRequest(reason="empty text")
    resp = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Access-Control-Allow-Origin": request.headers.get("Origin", "*"),
        }
    )
    await resp.prepare(request)
    async for ev in core.agent.run("desktop-text", text, "text"):
        await resp.write(
            f"data: {json.dumps({'type': ev.type, 'text': ev.text, **ev.data})}\n\n".encode()
        )
    return resp


# --- personas and voices --------------------------------------------------------------------------

PERSONA_EDITABLE = ("name", "description", "voice", "pocket_stock_voice", "kokoro_voices", "name_aliases", "color", "soul")


@ROUTES.get("/api/personas")
async def personas_list(request: web.Request):
    core = request.app["core"]
    return web.json_response({"active": core.persona.id, "personas": [
        p.model_dump(exclude={"soul"}) for p in persona_store.list_all()]})


@ROUTES.get("/api/personas/{pid}")
async def persona_get(request: web.Request):
    try:
        p = persona_store.load(request.match_info["pid"])
    except (FileNotFoundError, ValueError) as e:
        raise web.HTTPNotFound(reason=str(e))
    return web.json_response({**p.model_dump(), "docs": persona_store.FIELDS_DOC})


@ROUTES.post("/api/personas")
async def persona_create(request: web.Request):
    body = await request.json()
    name = str(body.get("name", "")).strip()
    if not name:
        raise web.HTTPBadRequest(reason="a persona needs a name")
    p = persona_store.create(name, str(body.get("description", "")))
    request.app["events"].publish("persona_created", id=p.id)
    return web.json_response(p.model_dump())


@ROUTES.put("/api/personas/{pid}")
async def persona_save(request: web.Request):
    core = request.app["core"]
    pid = request.match_info["pid"]
    try:
        current = persona_store.load(pid)
    except (FileNotFoundError, ValueError) as e:
        raise web.HTTPNotFound(reason=str(e))
    body = await request.json()
    updated = persona_store.Persona.model_validate({**current.model_dump(),
                                                    **{k: v for k, v in body.items() if k in PERSONA_EDITABLE}})
    if not updated.name.strip():
        raise web.HTTPBadRequest(reason="a persona needs a name")
    persona_store.save(updated)
    if pid == core.persona.id:  # edits to the active persona apply now
        await core.activate_persona(pid)
    return web.json_response(updated.model_dump())


@ROUTES.post("/api/personas/{pid}/activate")
async def persona_activate(request: web.Request):
    try:
        p = await request.app["core"].activate_persona(request.match_info["pid"])
    except (FileNotFoundError, ValueError) as e:
        raise web.HTTPNotFound(reason=str(e))
    return web.json_response(p.model_dump(exclude={"soul"}))


@ROUTES.delete("/api/personas/{pid}")
async def persona_delete(request: web.Request):
    pid = request.match_info["pid"]
    if pid == request.app["core"].persona.id:
        raise web.HTTPConflict(reason="activate another persona before deleting this one")
    try:
        persona_store.delete(pid)
    except (FileNotFoundError, ValueError) as e:
        raise web.HTTPNotFound(reason=str(e))
    return web.json_response({"ok": True})


@ROUTES.get("/api/voices")
async def voices_list(request: web.Request):
    """Reference clips in models/voices and the stock voices each engine offers."""
    import soundfile as sf

    core = request.app["core"]
    d = core.cfg.models_root / "voices"
    clips = []
    for wav in sorted(d.glob("*.wav")) if d.exists() else []:
        if wav.name.endswith(".ref.wav"):
            continue
        try:
            seconds = round(sf.info(str(wav)).duration, 1)
        except RuntimeError:
            continue
        cloned = sorted(p.name.split(".pocket-")[1].removesuffix(".safetensors") for p in d.glob(f"{wav.stem}.pocket-*.safetensors"))
        clips.append({"name": wav.stem, "seconds": seconds, "cloned": cloned})
    stock: dict[str, list[str]] = {"pocket": [], "kokoro": []}
    try:
        from pocket_tts.models.tts_model import _ORIGINS_OF_PREDEFINED_VOICES
        stock["pocket"] = sorted(_ORIGINS_OF_PREDEFINED_VOICES)
    except ImportError:
        pass
    kokoro = core.voice.engines.engines.get("kokoro") if core.voice else None
    if kokoro:
        stock["kokoro"] = sorted(kokoro.kokoro.get_voices())
    return web.json_response({"dir": str(d), "clips": clips, "stock": stock})


@ROUTES.post("/api/voices")
async def voice_upload(request: web.Request):
    """Body: an audio file (wav, flac, ogg). Saved as models/voices/<name>.wav, mono, for cloning."""
    import io

    import soundfile as sf

    name = persona_store.slug(request.query.get("name", ""))
    data = await request.read()
    try:
        audio, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    except RuntimeError:
        raise web.HTTPBadRequest(reason="not a WAV, FLAC or OGG file")
    seconds = len(audio) / sr
    if seconds < 3:
        raise web.HTTPBadRequest(reason=f"clip is {seconds:.1f} s; give at least 3 s (10-30 s of clean speech is best)")
    d = request.app["core"].cfg.models_root / "voices"
    d.mkdir(parents=True, exist_ok=True)
    sf.write(str(d / f"{name}.wav"), audio.mean(axis=1), sr)
    for old in d.glob(f"{name}.pocket-*.safetensors"):  # a replaced clip must be cloned again
        old.unlink()
    return web.json_response({"name": name, "seconds": round(seconds, 1)})


def make_app(core, token: str) -> web.Application:
    app = web.Application(middlewares=[cors_and_auth], client_max_size=64 * 2**20)  # voice clip uploads
    app["core"], app["token"], app["events"] = core, token, core.events
    app.add_routes(ROUTES)
    return app
