"""ah-core local API on 127.0.0.1:8766 (7.2). Bearer token on every route (SEC-02)."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import re
import time
from collections import deque
from pathlib import Path

from aiohttp import web
from loguru import logger

from ah import config
from ah import persona as persona_store
from ah.agent import anilist_auth, phone
from ah.models_manager import manager

ROUTES = web.RouteTableDef()


class Events:
    """Fan-out for GET /api/events (downloads, profile switches, health, errors)."""

    def __init__(self):
        self.queues: set[asyncio.Queue] = set()

    def publish(self, kind: str, **data) -> None:
        for q in self.queues:
            with contextlib.suppress(asyncio.QueueFull):  # a stalled viewer misses events, never grows memory
                q.put_nowait({"type": kind, "ts": time.time(), **data})


def _basic_password(auth: str) -> str:
    """HTTP Basic auth's password (OwnTracks can only send user + password): the webhook token, any user name."""
    import base64
    import binascii

    try:
        return base64.b64decode(auth.removeprefix("Basic ")).decode("utf-8").partition(":")[2]
    except (binascii.Error, UnicodeDecodeError):
        return ""


@web.middleware
async def cors_and_auth(request: web.Request, handler):
    if request.method == "OPTIONS":
        resp = web.Response()
    else:
        # Webhooks carry their own token (WEBHOOK_TOKEN): senders never get the API token that controls everything.
        hook = request.path.startswith("/webhook/") or request.path in ("/phone", "/phone/ws")
        token = config.secret("WEBHOOK_TOKEN") if hook else request.app["token"]
        auth = request.headers.get("Authorization", "")
        got = (request.headers.get("X-Webhook-Token", "") if hook else "") or (
            _basic_password(auth) if hook and auth.startswith("Basic ") else auth.removeprefix("Bearer ")
        ) or request.query.get("token", "")
        if not token:  # webhooks stay closed until a token exists
            got, token = "x", "y"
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
        resp.headers["Access-Control-Expose-Headers"] = "X-Saved-To"  # Settings → Speak shows where it saved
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
            "voice_state": getattr(core.voice, "_bus_state", None),  # the console's sphere starts in sync
            "model": core.runtime.model,
            "backend": core.runtime.kind,
            "language": core.cfg.general.language,
            "llm": core.llm_status,
            "tts": core.voice.engines.describe() if core.voice else None,
            # The speech-to-speech testbed: absent when off; its state and who answered the latest turn.
            "s2s": ({"status": s.status, "last": s.last} if (s := getattr(core.voice, "s2s", None)) else None),
            "issues": core.agent.issues(),  # runs that went wrong in the last 24 h, by kind
            "persona": {"id": core.persona.id, "name": core.persona.name, "color": core.persona.color},
            "discord": core.discord.info() if core.discord else None,
            "telegram": core.telegram.info() if core.telegram else None,
            "userbot": core.userbot.info() if getattr(core, "userbot", None) else None,
            "secrets": {k: bool(config.secret(k)) for k in SECRET_KEYS},  # set or not, never the values
            "senses": getattr(core, "sense_status", {}),  # money, friends, wishlist...: last result or error
            "calendar": {"provider": core.cfg.calendar.provider, "connected": core.calendar.connected(),
                         "client_id": core.cfg.calendar.client_id, "accounts": core.calendar.accounts(),
                         "redirect": calendar_redirect(),
                         "secret_set": bool(config.secret("GOOGLE_CLIENT_SECRET"))},
            "phone": phone.state(core.cfg),
            "anilist": anilist_auth.status(core.cfg),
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
    q: asyncio.Queue = asyncio.Queue(maxsize=500)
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
    """?defaults=1: the built-in values instead, for Settings' per-row "Reset"."""
    cfg = config.Config() if request.query.get("defaults") else request.app["core"].cfg
    return web.json_response(cfg.model_dump())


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


ENGINES = ("llama", "lmstudio", "openrouter")


@ROUTES.get("/api/models")
async def list_models(request: web.Request):
    """The Models tab: `engine` (default: the one running) lists that engine's models, so one can be picked and
    switched to in one go, whichever engine runs now."""
    from ah.models_manager.runtime import make_runtime

    core = request.app["core"]
    engine = request.query.get("engine") or core.runtime.kind
    if engine not in ENGINES:
        raise web.HTTPBadRequest(reason=f"engine must be one of {', '.join(ENGINES)}")
    rt = core.runtime if engine == core.runtime.kind else make_runtime(
        core.cfg.model_copy(update={"llm": core.cfg.llm.model_copy(update={"backend": engine})}), core.logs)
    error = ""
    try:
        models = await rt.models()
    except Exception as e:  # LM Studio down, no OpenRouter key: say so in the Models tab
        models, error = [], str(e)
    finally:
        if rt is not core.runtime:
            await rt.client.close()
    llm = core.cfg.llm
    return web.json_response({
        "backend": core.runtime.kind, "engine": engine, "lmstudio_url": llm.lmstudio_url, "error": error,
        "models": models,
        "chosen": {"llama": llm.primary_model, "lmstudio": llm.lmstudio_model, "openrouter": llm.openrouter_model},
        "fallback": {"backend": llm.fallback_backend, "budget_day_usd": llm.budget_day_usd,
                     "budget_month_usd": llm.budget_month_usd, "fell_back": core.fell_back,
                     "wanted": core.wanted_backend, "spent": core.spent, "over": core.over_budget()},
        "openrouter_key": bool(config.secret("OPENROUTER_API_KEY")),
        "profiles": {"desk": core.cfg.llm.lmstudio_model if core.runtime.kind == "lmstudio" else core.cfg.llm.primary_model,
                     "game": core.cfg.llm.game_model, "worker": core.cfg.llm.worker_model,
                     "loaded": core.agent.model, "wanted": core.wanted_model(), "profile": core.profile,
                     "persona": {"id": core.persona.id, "name": core.persona.name, "model": core.persona.model}},
        "dir": str(core.cfg.llm_dir), "downloads": list(DOWNLOADS.values()),
    })


# --- downloading models from Hugging Face ----------------------------------------------------------------------
DOWNLOADS: dict[str, dict] = {}  # file -> {repo, file, total, done, state, error}


@ROUTES.get("/api/models/hf")
async def hf_search(request: web.Request):
    """GGUF repos on Hugging Face for a search, most downloaded first; with `repo`, that repo's .gguf files."""
    from huggingface_hub import HfApi

    hf, repo = HfApi(), request.query.get("repo", "").strip()
    if repo:
        info = await asyncio.to_thread(hf.model_info, repo, files_metadata=True, token=config.secret("HF_TOKEN") or None)
        # mmproj-*.gguf: the vision add-on, listed after the models; it lands beside the model (manager.vision_file)
        files = [{"file": s.rfilename, "size": s.size or 0, "vision": "mmproj" in s.rfilename.lower()}
                 for s in info.siblings or []
                 if s.rfilename.endswith(".gguf") and ("-of-" not in s.rfilename or "-00001-of-" in s.rfilename)]
        for f in files:  # a split model: its total size, all shards
            if "-00001-of-" in f["file"]:
                prefix = f["file"].split("-00001-of-")[0]
                f["size"] = sum(s.size or 0 for s in info.siblings if s.rfilename.startswith(prefix + "-"))
        return web.json_response({"repo": repo, "files": sorted(files, key=lambda f: (f["vision"], f["size"])),
                                  "gated": bool(getattr(info, "gated", False)), "hf_login": bool(config.secret("HF_TOKEN"))})
    q = request.query.get("q", "").strip()
    found = await asyncio.to_thread(lambda: list(hf.list_models(search=q or None, filter="gguf", sort="downloads",
                                                                 limit=15)))
    return web.json_response({"repos": [{"repo": m.id, "downloads": m.downloads or 0, "likes": m.likes or 0,
                                         "updated": str(m.last_modified or "")[:10]} for m in found]})


@ROUTES.post("/api/models/download")
async def hf_download(request: web.Request):
    """Downloads a .gguf (all shards of a split one) into the models folder, in the background; progress in
    /api/models (downloads). The user picked the repo and file in Settings → Models."""
    from huggingface_hub import HfApi, hf_hub_download

    core = request.app["core"]
    body = await request.json()
    repo, file = str(body.get("repo", "")).strip(), str(body.get("file", "")).strip()
    if not repo or not file.endswith(".gguf") or ".." in file:
        raise web.HTTPBadRequest(reason="pick a .gguf file of a Hugging Face repo")
    if DOWNLOADS.get(file, {}).get("state") == "downloading":
        raise web.HTTPConflict(reason="already downloading")
    token = config.secret("HF_TOKEN") or None  # gated repos: the friend's own token (Settings → Setup)
    info = await asyncio.to_thread(HfApi().model_info, repo, files_metadata=True, token=token)
    prefix = file.split("-00001-of-")[0] + "-" if "-00001-of-" in file else None
    parts = [s for s in info.siblings or [] if s.rfilename == file or (prefix and s.rfilename.startswith(prefix))]
    if not parts:
        raise web.HTTPNotFound(reason="no such file in that repo")
    # The repo's folder, wherever it already is (LM Studio nests it under the publisher): the vision add-on has to
    # sit beside the model it belongs to.
    name, root = repo.split("/")[-1], core.cfg.llm_dir
    dest = next((d for d in [root / name, *root.glob(f"*/{name}")] if d.is_dir()), root / name)
    st = DOWNLOADS[file] = {"repo": repo, "file": file, "total": sum(s.size or 0 for s in parts), "done": 0,
                            "state": "downloading", "error": "", "dir": str(dest)}

    def run():
        for s in parts:
            hf_hub_download(repo, s.rfilename, local_dir=dest, token=token)

    def landed() -> int:
        return sum(p.stat().st_size for p in dest.rglob("*") if p.is_file()) if dest.exists() else 0

    before = await asyncio.to_thread(landed)  # the folder may already hold the model (a vision add-on joining it)

    async def watch():
        task = asyncio.create_task(asyncio.to_thread(run))
        while not task.done():  # progress: what has landed so far, finished files and partial ones
            st["done"] = max(0, await asyncio.to_thread(landed) - before)
            core.events.publish("model_download", **st)
            await asyncio.sleep(2)
        try:
            task.result()
            st.update(state="done", done=st["total"])
            logger.info("model download done: {}/{}", repo, file)
            if "mmproj" in file.lower() and core.runtime.kind == "llama" and core.agent.model:
                await core.switch_model(core.agent.model)  # presets are read at start: now it can see
        except Exception as e:
            st.update(state="error", error=str(e)[:300])
            logger.warning("model download failed: {}/{}: {}", repo, file, e)
        core.events.publish("model_download", **st)

    asyncio.create_task(watch(), name=f"download:{file}")
    logger.info("model download: {}/{} ({:.1f} GB) to {}", repo, file, st["total"] / 1e9, dest)
    return web.json_response(st)


@ROUTES.post("/api/models/open-folder")
async def models_open_folder(request: web.Request):
    """Explorer at the models folder (this PC only: the API listens on 127.0.0.1)."""
    d = request.app["core"].cfg.llm_dir
    d.mkdir(parents=True, exist_ok=True)
    os.startfile(d)  # noqa: S606 (a folder we own, never user input)
    return web.json_response({"ok": True, "dir": str(d)})


@ROUTES.put("/api/llm/backend")
async def set_backend(request: web.Request):
    """Run `model` (optional: that engine's chosen one) on `backend`, switching engine and model in one go."""
    body = await request.json()
    backend, model = body.get("backend"), str(body.get("model") or "").strip() or None
    if backend not in ENGINES:
        raise web.HTTPBadRequest(reason=f"backend must be one of {', '.join(ENGINES)}")
    core = request.app["core"]
    try:
        if backend == core.runtime.kind and model and backend == "llama":  # same engine: the hot swap
            core.cfg = core.cfg.model_copy(update={"llm": core.cfg.llm.model_copy(update={"primary_model": model})})
            config.save(core.cfg)
            await core.switch_model(model)
        else:
            await core.set_backend(backend, body.get("lmstudio_url") or None, model=model)
    except Exception as e:  # nothing changed: the old backend keeps serving
        raise web.HTTPBadGateway(reason=str(e))
    return web.json_response({"ok": True, "backend": backend, "model": core.agent.model})


@ROUTES.put("/api/profiles/{profile:desk|game}")
async def assign(request: web.Request):
    """MM-07. Desk sets the primary model; game sets the one loaded while a game holds the GPU (hot swap)."""
    core = request.app["core"]
    body = await request.json()
    wanted = str(body.get("model", ""))
    if request.match_info["profile"] == "game" and not wanted:  # "Same as the desk model": no swap while gaming
        core.cfg = core.cfg.model_copy(update={"llm": core.cfg.llm.model_copy(update={"game_model": ""})})
        config.save(core.cfg)
        await core.follow_model()
        return web.json_response({"ok": True, "model": "", "profile": "game"})
    models = {m["id"]: m for m in await core.runtime.models()}
    m = models.get(wanted) or models.get(wanted.lower())
    if not m:
        raise web.HTTPNotFound(reason="unknown model")
    if not m["tools_ok"] and not body.get("override"):
        raise web.HTTPConflict(
            reason="chat only, not for tools (MM-06); pass override to assign anyway"
        )
    if request.match_info["profile"] == "game":  # its own model now: loaded while a game holds the GPU
        core.cfg = core.cfg.model_copy(update={"llm": core.cfg.llm.model_copy(update={"game_model": m["id"]})})
        config.save(core.cfg)
        await core.follow_model()
        return web.json_response({"ok": True, "model": m["id"], "profile": "game"})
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

    # The agent's own tools too (desk, phone, calls, calendar, jobs, Discord...): they're half of what it can do.
    builtin = [{"name": t.name, "description": t.description, "area": t.fn.__module__.rsplit(".", 1)[-1],
                "risk": t.risk if isinstance(t.risk, str) else "depends", "channels": sorted(t.channels)}
               for t in core.agent.tools.values()]
    return web.json_response({"config": str(CONFIG), "exists": CONFIG.exists(), "builtin": builtin,
                              "servers": core.hub.status() if core.hub else [],
                              "disabled": core.cfg.agent.disabled_tools})


@ROUTES.post("/api/mcp/reload")
async def mcp_reload(request: web.Request):
    try:
        return web.json_response({"servers": await request.app["core"].reload_mcp()})
    except json.JSONDecodeError as e:  # a typo in the file: say where, not a bare 500 (2026-10-27, line 38)
        raise web.HTTPBadRequest(reason=f"config/mcp.json isn't valid JSON: {e.msg} at line {e.lineno}, column {e.colno}")


@ROUTES.post("/api/mcp/validate")
async def mcp_validate(request: web.Request):
    """Pings each server; the ones that don't answer are reconnected."""
    core = request.app["core"]
    if not core.hub:
        return web.json_response({"servers": []})
    servers = await core.hub.validate()
    core.events.publish("mcp", servers=servers)
    return web.json_response({"servers": servers})


@ROUTES.get("/api/approvals")
async def approvals(request: web.Request):
    """Pending approvals (AG-19), so the UI can show Yes/No for any of them."""
    return web.json_response([{"id": a.id, "summary": a.summary, "risk": a.risk, "tool": a.tool, "channel": a.channel,
                               "args": a.args, "doing": a.doing}
                              for a in request.app["core"].agent.approvals.values() if not a.future.done()])


@ROUTES.post("/api/approvals/{id}")
async def approve(request: web.Request):
    """The UI's Yes/No, or yes with edited arguments ({"yes": true, "args": {...}}: the console's Edit & Override).
    Bearer-token protected like every route: only the local user's UI can answer."""
    body = await request.json()
    yes, args = bool(body.get("yes")), body.get("args")
    if not request.app["core"].agent.resolve(request.match_info["id"], yes,
                                             args=args if isinstance(args, dict) else None):
        raise web.HTTPNotFound(reason="no pending approval with that id (already decided or expired)")
    return web.json_response({"ok": True})


@ROUTES.post("/api/calendar/connect")
async def calendar_connect(request: web.Request):
    """CAL-01: opens the provider's sign-in in the default browser; the token arrives on a loopback port."""
    core = request.app["core"]
    try:
        url = await core.calendar.connect()
    except ValueError as e:
        raise web.HTTPBadRequest(reason=str(e))
    core._calendar_tools()
    return web.json_response({"url": url})


def calendar_redirect() -> str:
    from ah.agent.calendar import REDIRECT

    return REDIRECT


@ROUTES.delete("/api/calendar/accounts/{account}")
async def calendar_disconnect(request: web.Request):
    """Removes one connected account (its refresh token leaves .env); the others stay."""
    core, account = request.app["core"], request.match_info["account"]
    if account not in core.calendar.accounts():
        raise web.HTTPNotFound(reason="no such connected account")
    core.calendar.disconnect(account)
    return web.json_response({"accounts": core.calendar.accounts()})


@ROUTES.get("/api/money/items")
async def money_items(request: web.Request):
    """The banks in use, and the ones Pluggy announced (its webhook) that aren't yet, all named by Pluggy."""
    return web.json_response(await money_state(request.app["core"]))


async def money_state(core) -> dict:
    from ah.agent import money

    using = core.cfg.money.item_ids
    return {"using": await money.items(using), "found": await money.items([i for i in money.found() if i not in using]),
            "public_url": core.cfg.hub.public_url}


@ROUTES.post("/api/money/watch")
async def money_watch(request: web.Request):
    """"Find my banks": registers the Pluggy webhook to the tunnel (hub.public_url)."""
    from ah.agent import money

    core = request.app["core"]
    if not core.cfg.hub.public_url.startswith("https://"):
        raise web.HTTPBadRequest(reason="set the tunnel's address first (https://…, Options → Public endpoint)")
    try:
        status = await money.watch(core.cfg.hub.public_url, config.secret("WEBHOOK_TOKEN"))
    except Exception as e:
        raise web.HTTPBadRequest(reason=str(e)[:300])
    return web.json_response({"status": status, **await money_state(core)})


@ROUTES.post("/api/money/items")
async def money_item_add(request: web.Request):
    """Adds a bank by Item ID once Pluggy confirms it exists and these keys can read it."""
    from ah.agent import money

    core = request.app["core"]
    item = str((await request.json()).get("id", "")).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", item):
        raise web.HTTPBadRequest(reason="an Item ID looks like 8-4-4-4-12 hex digits (a UUID)")
    found = (await money.items([item]))[0]
    if found.get("error"):
        raise web.HTTPBadRequest(reason=f"Pluggy: {found['error']}")
    if item not in core.cfg.money.item_ids:
        m = core.cfg.money.model_copy(update={"item_ids": [*core.cfg.money.item_ids, item]})
        core.cfg = core.cfg.model_copy(update={"money": m})
        config.save(core.cfg)
        core.apply_settings()
        logger.info("money: added {} ({})", found["name"], item[:8])
    return web.json_response(await money_state(core))


@ROUTES.delete("/api/money/items/{item}")
async def money_item_remove(request: web.Request):
    core, item = request.app["core"], request.match_info["item"]
    m = core.cfg.money.model_copy(update={"item_ids": [i for i in core.cfg.money.item_ids if i != item]})
    core.cfg = core.cfg.model_copy(update={"money": m})
    config.save(core.cfg)
    core.apply_settings()
    return web.json_response(await money_state(core))


LOG_TAIL_START = 64 * 1024  # a first read shows the last 64 KB; later reads only what's new


@ROUTES.get("/api/logs")
async def logs(request: web.Request):
    """Settings → Logs: the log files, and one of them from `offset` on (0 = its tail). The UI polls with the
    offset it got back, so each call returns only new lines. A file that shrank (rotated) restarts from its tail."""
    d = Path(os.path.expandvars(request.app["core"].cfg.general.data_dir)) / "logs"
    files = sorted((p for p in d.glob("*.log") if p.is_file()), key=lambda p: -p.stat().st_mtime) if d.exists() else []
    name = request.query.get("file") or (files[0].name if files else "")
    f = d / name
    if not name or f.parent != d or f.suffix != ".log" or not f.is_file():  # only files in the logs folder
        return web.json_response({"files": [p.name for p in files], "file": "", "text": "", "offset": 0})
    size = f.stat().st_size
    try:
        offset = int(request.query.get("offset", 0))
    except ValueError:
        offset = 0
    if offset <= 0 or offset > size:
        offset = max(0, size - LOG_TAIL_START)
    with open(f, "rb") as fh:
        fh.seek(offset)
        data = fh.read(min(size - offset, 2 * 1024 * 1024))
    return web.json_response({"files": [p.name for p in files], "file": name, "offset": offset + len(data),
                              "text": data.decode("utf-8", "replace")})


@ROUTES.post("/api/speak")
async def speak(request: web.Request):
    """Settings → Speak: the text in the active persona's voice, saved as a WAV in <data_dir>\\tts\\generated
    and returned for playback. Same engine, leveller and manner of speech as her replies."""
    from ah.speech import notes, tts_engine

    core = request.app["core"]
    body = await request.json()
    text = str(body.get("text", "")).strip()
    if not text or len(text) > 5000:
        raise web.HTTPBadRequest(reason="write some text (up to 5000 characters)")
    if not core.voice:
        raise web.HTTPConflict(reason="voice is off in ah-core")
    tts_engine.set_emotion(str(body.get("emotion", "neutral")))
    try:
        wav = (await notes.synthesize(core, text, wav=True)).getvalue()
    finally:
        tts_engine.set_emotion("neutral")
    headers = {"X-Saved-To": save_speech(core, text, wav)} if body.get("save", True) else {}
    return web.Response(body=wav, content_type="audio/wav", headers=headers)


@ROUTES.post("/api/speak/save")
async def speak_save(request: web.Request):
    """Settings → Speak → Save: keep a generation that was made with saving off (the WAV comes back as is)."""
    wav = await request.read()
    if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        raise web.HTTPBadRequest(reason="not a WAV")
    return web.json_response({"saved": save_speech(request.app["core"], request.query.get("text", ""), wav)})


def save_speech(core, text: str, wav: bytes) -> str:
    d = Path(os.path.expandvars(core.cfg.general.data_dir)) / "tts" / "generated"
    d.mkdir(parents=True, exist_ok=True)
    slug = "-".join(re.findall(r"[a-z0-9]+", text.lower())[:6])[:48] or "speech"
    path = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{core.persona.id}-{slug}.wav"
    path.write_bytes(wav)
    return str(path)


@ROUTES.post("/api/anilist/connect")
async def anilist_connect(request: web.Request):
    """Opens AniList's consent page in the browser; the token arrives on 127.0.0.1:8774 (anilist_auth)."""
    try:
        return web.json_response({"url": await anilist_auth.connect(request.app["core"])})
    except ValueError as e:
        raise web.HTTPBadRequest(reason=str(e))


# Keys and secrets the integrations need, typed in Settings → Integrations: into .env, never config or logs.
# The value says what takes effect without a restart.
SECRET_KEYS = {"TELEGRAM_BOT_TOKEN": "restart", "TELEGRAM_API_ID": "now", "TELEGRAM_API_HASH": "now",
               "DISCORD_BOT_TOKEN": "restart", "GOOGLE_CLIENT_SECRET": "now", "ANILIST_CLIENT_SECRET": "now",
               "PLUGGY_CLIENT_ID": "now", "PLUGGY_CLIENT_SECRET": "now", "STEAM_API_KEY": "now",
               "CLAUDE_CODE_OAUTH_TOKEN": "now", "HF_TOKEN": "now", "GOOGLE_MAPS_API_KEY": "now",
               "OPENROUTER_API_KEY": "now"}


# --- Settings → Setup: every download of a fresh install, one button each (ah/downloads.py) ---------------------
@ROUTES.get("/api/setup")
async def setup_list(request: web.Request):
    from ah import downloads

    return web.json_response({"items": await asyncio.to_thread(downloads.listing), "hf_login": bool(downloads.hf_token())})


@ROUTES.get("/api/setup/{id}")
async def setup_item(request: web.Request):
    """For the dialog before a download: the size from the source, and whether a login stands in the way."""
    from ah import downloads

    i = downloads.BY_ID.get(request.match_info["id"])
    if not i:
        raise web.HTTPNotFound(reason="no such download")
    try:
        size = await downloads.size(i["id"])
    except Exception as e:  # gated repos refuse even the file list without access: the dialog says why
        size, err = 0, f"{type(e).__name__}"
    else:
        err = ""
    return web.json_response({"size": size, "blocked": await asyncio.to_thread(downloads.gated_ok, i), "error": err,
                              "steps": downloads.HF_STEPS if i.get("login") else []})


@ROUTES.post("/api/setup/{id}")
async def setup_start(request: web.Request):
    from ah import downloads

    core = request.app["core"]
    i = downloads.BY_ID.get(request.match_info["id"])
    if not i or i["kind"] == "models_tab":
        raise web.HTTPNotFound(reason="no such download")
    if why := await asyncio.to_thread(downloads.gated_ok, i):
        raise web.HTTPForbidden(reason=why)
    return web.json_response(downloads.start(i["id"], core.events.publish))


@ROUTES.put("/api/secret")
async def secret_put(request: web.Request):
    body = await request.json()
    key, value = str(body.get("key", "")), str(body.get("value", "")).strip()
    if key not in SECRET_KEYS:
        raise web.HTTPBadRequest(reason=f"{key or 'that'} isn't a key Settings can set")
    if not value or len(value) > 300 or any(c.isspace() for c in value):
        raise web.HTTPBadRequest(reason="paste the value only: no spaces, at most 300 characters")
    if key == "TELEGRAM_API_ID" and not value.isdigit():
        raise web.HTTPBadRequest(reason="the api_id is a number (my.telegram.org → API development tools)")
    config.set_secret(key, value)
    logger.info("Settings: {} saved to .env{}", key, " (takes effect after a restart)" if SECRET_KEYS[key] == "restart" else "")
    core = request.app["core"]
    if key.startswith("TELEGRAM_API"):
        core.start_userbot()
    return web.json_response({"ok": True, "restart": SECRET_KEYS[key] == "restart"})


@ROUTES.get("/api/flow")
async def flow_recent(request: web.Request):
    """Settings → Flow on opening: the last flows (then live ones come from /api/events) and each node's state."""
    from ah import flow

    return web.json_response({"recent": list(flow.RECENT),
                              "senses": getattr(request.app["core"], "sense_status", {})})


# What each sense keeps on the core after a refresh (agent/context.py), shown when its row is expanded.
SENSE_DATA = {"agenda": ["agenda"], "new_events": ["new_events"], "weather": ["weather"], "travel": ["travel"],
              "mail": ["mail"], "anime": ["watching", "new_episodes"], "pc": ["pc"], "money": ["money"],
              "friends": ["friends"], "wishlist": ["sales"]}


def _trim(v, depth=0):
    """Long lists cut to 40 items and deep nesting to 4 levels: a drawer, not a dump."""
    if isinstance(v, dict):
        return {str(k): _trim(x, depth + 1) for k, x in v.items()} if depth < 4 else "…"
    if isinstance(v, (list, tuple)):
        return [_trim(x, depth + 1) for x in v[:40]] + ([f"… {len(v) - 40} more"] if len(v) > 40 else []) if depth < 4 else "…"
    return v if isinstance(v, (str, int, float, bool)) or v is None else str(v)


@ROUTES.get("/api/sense/{name}")
async def sense_detail(request: web.Request):
    """Console → Mind → Senses, one sense expanded: its status, clock and everything its last refresh found."""
    from ah.agent import context

    core, name = request.app["core"], request.match_info["name"]
    every = {fn.__name__.lstrip("_"): s for fn, s in context.REFRESH}
    if name == "phone":
        data = phone.state(core.cfg)
    elif name == "feeds":
        rows = core.agent.db.execute("SELECT title, link, feed, ts FROM feed_items ORDER BY ts DESC LIMIT 30").fetchall() \
            if core.agent.db.execute("SELECT 1 FROM sqlite_master WHERE name='feed_items'").fetchone() else []
        data = [{"title": t, "link": li, "feed": f, "ts": ts} for t, li, f, ts in rows]
    elif name in SENSE_DATA:
        keys = SENSE_DATA[name]
        data = {k: getattr(core, k, None) for k in keys} if len(keys) > 1 else getattr(core, keys[0], None)
    else:
        data = None
    return web.json_response({"name": name, "status": getattr(core, "sense_status", {}).get(name),
                              "every_s": every.get(name), "data": _trim(data)})


@ROUTES.get("/api/models/floor")
async def models_floor(request: web.Request):
    """Settings → Models floor plan on opening: which model fills each place, where it runs, and its last outputs
    (then live ones come from /api/events, type "model")."""
    from ah import flow
    from ah.agent import decide, rank

    core = request.app["core"]
    cfg = core.cfg
    tts = getattr(getattr(core, "voice", None), "engines", None)
    gone = bool(getattr(core, "unloaded_for", ""))
    lm = rank.LTR.exists()
    places = {
        "vad": {"model": "Silero VAD", "device": "CPU", "up": bool(core.voice)},
        "asr": {"model": "Nemotron 3.5 ASR 0.6B (INT4)", "device": "CPU", "up": bool(core.voice)},
        "speaker": {"model": "ResNet34 voiceprint (VoxCeleb)", "device": "CPU", "up": bool(core.voice)},
        "turn": {"model": "Smart Turn v3.2", "device": "CPU", "up": bool(core.voice)},
        "d1": {"model": (decide.model_file() or Path("not installed")).stem, "device": "GPU", "up": decide.running()},
        "llm": {"model": core.agent.model or "none", "device": "GPU", "up": not gone},
        "embed": {"model": (rank.model_file() or Path("hashed n-grams")).stem, "device": "CPU", "up": True},
        "tts": {"model": getattr(tts, "live", "") or cfg.tts.live_engine, "device": "CPU", "up": bool(core.voice)},
        "rank": {"model": "logistic ranker" if lm else "impact × urgency × alignment × confidence × novelty",
                 "device": "CPU", "up": True},
    }
    return web.json_response({"places": places, "recent": {k: list(v) for k, v in flow.MODELS.items()}})


JOB_FIELDS = ("prompt", "kind", "at", "every_minutes", "time", "days", "day", "until", "enabled")


@ROUTES.get("/api/jobs")
async def jobs_list(request: web.Request):
    """Settings → Schedule: every scheduled job, on or off, the agent's and the user's."""
    return web.json_response(request.app["core"].jobs.all_jobs())


@ROUTES.post("/api/jobs")
async def jobs_create(request: web.Request):
    body = await request.json()
    if not str(body.get("prompt", "")).strip():
        raise web.HTTPBadRequest(reason="say what it should do when it's due")
    ok, out = await request.app["core"].jobs.schedule(
        str(body["prompt"]).strip()[:2000], **{k: body.get(k) for k in JOB_FIELDS[1:-1]})
    if not ok:
        raise web.HTTPBadRequest(reason=out)
    return web.json_response(request.app["core"].jobs.all_jobs())


@ROUTES.patch("/api/jobs/{id}")
async def jobs_update(request: web.Request):
    body = await request.json()
    if err := request.app["core"].jobs.update_job(request.match_info["id"], {k: body[k] for k in JOB_FIELDS if k in body}):
        raise web.HTTPBadRequest(reason=err)
    return web.json_response(request.app["core"].jobs.all_jobs())


@ROUTES.delete("/api/jobs/{id}")
async def jobs_delete(request: web.Request):
    if not request.app["core"].jobs.delete_job(request.match_info["id"]):
        raise web.HTTPNotFound(reason="no such job")
    return web.json_response(request.app["core"].jobs.all_jobs())


@ROUTES.get("/api/board")
async def board_list(request: web.Request):
    """Settings → Board: every card, plus the approvals waiting on the user (they belong in "waiting")."""
    core = request.app["core"]
    return web.json_response({"cards": core.board.cards(),
                              "approvals": [{"id": a.id, "summary": a.summary, "tool": a.tool, "channel": a.channel}
                                            for a in core.agent.approvals.values() if not a.future.done()]})


@ROUTES.post("/api/board")
async def board_add(request: web.Request):
    body = await request.json()
    if not str(body.get("title", "")).strip():
        raise web.HTTPBadRequest(reason="give the card a title")
    try:
        request.app["core"].board.add(str(body["title"]), str(body.get("project", "")), str(body.get("notes", "")),
                                      body.get("status", "todo"), body.get("owner", "user"), str(body.get("due", "")),
                                      int(body.get("priority", 2)), body.get("parent") or None)
    except ValueError as e:
        raise web.HTTPBadRequest(reason=str(e)) from e
    return await board_list(request)


@ROUTES.patch("/api/board/{id}")
async def board_update(request: web.Request):
    from ah.agent.board import FIELDS

    body = await request.json()
    if err := request.app["core"].board.update(request.match_info["id"], **{k: body[k] for k in FIELDS if k in body}):
        raise web.HTTPBadRequest(reason=err)
    return await board_list(request)


def _workspace(core) -> Path:
    return Path(os.path.expandvars(str(core.cfg.paths.workspace))).resolve()


@ROUTES.get("/api/workspace")
async def workspace_list(request: web.Request):
    """The console's canvas: files the agent wrote in the workspace (projects/...), newest first."""
    root = _workspace(request.app["core"])
    files = [p for p in root.rglob("*") if p.is_file() and not any(x.startswith(".") for x in p.relative_to(root).parts)] \
        if root.exists() else []
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return web.json_response([{"path": p.relative_to(root).as_posix(), "size": p.stat().st_size,
                               "mtime": p.stat().st_mtime} for p in files[:300]])


@ROUTES.get("/api/workspace/file")
async def workspace_file(request: web.Request):
    """One workspace file's text, read-only. Only inside the workspace folder; text up to 512 KB."""
    root = _workspace(request.app["core"])
    p = (root / request.query.get("path", "")).resolve()
    if not p.is_relative_to(root) or not p.is_file():
        raise web.HTTPNotFound(reason="no such file in the workspace")
    if p.stat().st_size > 512 * 1024:
        raise web.HTTPBadRequest(reason="too big to show here (over 512 KB)")
    return web.json_response({"path": p.relative_to(root).as_posix(), "mtime": p.stat().st_mtime,
                              "text": p.read_text("utf-8", errors="replace")})


@ROUTES.get("/api/telemetry")
async def telemetry(request: web.Request):
    """The console's HUD: the model, recent runs (time, tokens, throughput), tokens today, the PC, the process."""
    import psutil

    core = request.app["core"]
    runs = []
    log = config.ROOT / "logs" / f"agent-{time.strftime('%Y-%m-%d')}.jsonl"
    if log.exists():
        for line in log.read_text("utf-8").splitlines()[-400:]:
            with contextlib.suppress(ValueError):
                r = json.loads(line)
                if "channel" in r and "ms" in r:
                    runs.append({k: r.get(k) for k in ("ts", "channel", "ms", "gen_ms", "prompt_tokens", "output_tokens",
                                                        "estimated", "kind", "context")})
    out_today = sum(r.get("output_tokens") or 0 for r in runs)
    in_today = sum(r.get("prompt_tokens") or 0 for r in runs)  # one-line calls count for tokens, not as runs
    runs = [r for r in runs if r.get("kind") != "line"]
    proc = psutil.Process()
    vm = psutil.virtual_memory()
    return web.json_response({
        "model": core.agent.model, "backend": core.cfg.llm.backend, "llm": getattr(core, "llm_status", ""),
        "ctx": core.cfg.llm.primary_ctx,
        "runs": runs[-30:], "tokens_today": {"in": in_today, "out": out_today}, "runs_today": len(runs),
        "pc": getattr(core, "pc", {}) or {}, "ram": {"used_pct": vm.percent, "core_mb": round(proc.memory_info().rss / 2**20)},
        "cpu_pct": psutil.cpu_percent(interval=None),
        "queue": sum(1 for t in core.jobs.tasks.values() if t.get("state") != "done"),
        "approvals": sum(1 for a in core.agent.approvals.values() if not a.future.done())})


@ROUTES.get("/api/context")
async def context_usage(request: web.Request):
    """The ContextGauge: what the next voice or text request holds, by kind."""
    channel = "voice" if request.query.get("channel") == "voice" else "text"
    agent = request.app["core"].agent
    return web.json_response(await asyncio.to_thread(agent.context_usage, f"desktop-{channel}", channel))


_DEBRIEF_LINE: dict[tuple, str] = {}  # (day, persona, runs // 5) -> its closing line: not one model call per open


@ROUTES.get("/api/debrief")
async def debrief(request: web.Request):
    """The Debrief: what the agent did for the user today, from the run traces and the audit log, closed by one
    line in the persona's voice."""
    import datetime as dt

    core = request.app["core"]
    db = core.agent.db
    start = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
    rows = db.execute("SELECT ts, channel, user_text, reply, tools FROM traces WHERE ts >= ? ORDER BY ts", (start,)).fetchall()
    acted = db.execute("SELECT ts, tool, summary FROM audit WHERE ts >= ? AND ok = 1 ORDER BY ts", (start,)).fetchall()
    recall = re.compile(r"recall|memory|moments|journal|graph_query|doc_search")
    events, tools_used = [], 0
    for ts, channel, asked, reply, tools in rows:
        names = [t.get("name", "") for t in json.loads(tools or "[]")]
        tools_used += len(names)
        kind = ("recall" if any(recall.search(n) for n in names) else "act" if names
                else "sense" if channel == "background" and "initiative" in (asked or "") else "speak")
        events.append({"h": round(time.localtime(ts).tm_hour + time.localtime(ts).tm_min / 60, 2), "kind": kind})
    hl = [{"at": time.strftime("%H:%M", time.localtime(ts)), "text": (summary or tool)[:110],
           "kind": "recall" if recall.search(tool) else "act"} for ts, tool, summary in acted][-6:]
    active = len({int(ts // 300) for ts, *_ in rows}) * 5  # minutes with something going on, in 5-min buckets
    stats = {"tools": tools_used, "memories": sum(1 for _, t, _ in acted if recall.search(t)), "actions": len(acted),
             "active_min": active, "runs": len(rows)}
    key = (dt.date.today().isoformat(), core.persona.id, len(rows) // 5)
    if key not in _DEBRIEF_LINE:
        user = core.cfg.general.user_name or "the user"
        brief = "; ".join(h["text"] for h in hl[-5:]) or "a quiet day, nothing done on their behalf"
        line = ""
        try:
            text = await core.agent.one_line(
                f"Close {user}'s day in ONE short spoken sentence, in your own voice, like the last line of a mission "
                f"debrief: no lists, no numbers, no tool names. Today you: {brief}.", channel="background", max_tokens=60)
            # small models echo the "(tool: args)" shape of the summaries; keep the first line that reads as speech
            line = next((s.strip().strip('"') for s in text.splitlines()
                         if s.strip() and not re.match(r"\s*[(\[{]|\s*\w+:\s", s)), "")
        except Exception:
            pass
        _DEBRIEF_LINE[key] = line or ("Quiet day." if not rows else "That's the day.")
    return web.json_response({"line": _DEBRIEF_LINE[key], "stats": stats, "events": events, "highlights": hl,
                              "first": time.strftime("%H:%M", time.localtime(rows[0][0])) if rows else "",
                              "last": time.strftime("%H:%M", time.localtime(rows[-1][0])) if rows else "",
                              "day": time.strftime("%a %d %b").upper(), "persona": core.persona.name})


@ROUTES.get("/api/budget")
async def budget(request: web.Request):
    """Settings → Budget: tokens spent, where, how fast, and what it would cost on paid models."""
    from ah.agent import budget as b

    days = max(1, min(int(request.query.get("days", "30") or 30), 365))
    out = await asyncio.to_thread(b.summary, days)
    core, llm = request.app["core"], request.app["core"].cfg.llm
    # OpenRouter: what it really cost, against the limits, and the key's own credit (when it's the runtime in use)
    out["openrouter"] = {"spent": await asyncio.to_thread(b.openrouter_spend), "limit_day": llm.budget_day_usd,
                         "limit_month": llm.budget_month_usd, "fell_back": core.fell_back, "wanted": core.wanted_backend,
                         "over": core.over_budget(), "account": None}
    if core.runtime.kind == "openrouter":
        with contextlib.suppress(Exception):
            out["openrouter"]["account"] = await core.runtime.account()
    return web.json_response(out)


@ROUTES.get("/api/awareness")
async def awareness(request: web.Request):
    """What the agent observed in 24 h, what initiative did with it, and why (Settings → Awareness)."""
    from ah.agent import context

    return web.json_response(context.awareness(request.app["core"]))  # the db connection stays on this thread


@ROUTES.get("/api/memory/graph")
async def memory_graph(request: web.Request):
    """Console → Memory: everything it remembers as nodes and links (graph.atlas). ?persona= shows another
    persona's moments and journal; the facts about the user are the same for all."""
    from ah.agent import graph

    pid = request.query.get("persona", "")
    if pid and not re.fullmatch(r"[a-z0-9_-]{1,40}", pid):
        raise web.HTTPBadRequest(reason="persona: an id")
    return web.json_response(await asyncio.to_thread(graph.atlas, request.app["core"], pid))


@ROUTES.get("/api/mood")
async def mood(request: web.Request):
    """The Mood panel: the chosen mode, and the persona's felt mood over the last 2 hours (the drift line)."""
    from ah.agent import inner

    from ah.agent import mood as m

    core = request.app["core"]
    pid = core.agent.persona.id
    eff = core.agent.mode()
    return web.json_response({"mode": core.cfg.general.mode, "effective": eff, "act": core.cfg.general.act,
                              "pace": m.pacing(core.cfg, eff), "line": inner.history(pid, hours=2, step_h=0.05),
                              "now": inner.get(pid)})


@ROUTES.get("/api/brain")
async def brain(request: web.Request):
    """Settings → Brain: everything behind the scenes (the gate, held back, decisions, work, habits, memory)."""
    from ah.agent import context, dreams, inner

    core = request.app["core"]
    out = context.brain(core)
    pid = core.agent.persona.id
    changes = config.DATA / "memory" / "changes.jsonl"
    identity = config.DATA / "harness" / "identity.jsonl"
    out.update(inner=inner.get(pid), mood_line=inner.history(pid), journal=dreams.entries(pid, 5),
               memory_changes=[json.loads(ln) for ln in changes.read_text("utf-8").splitlines()[-15:]][::-1]
               if changes.exists() else [],
               identity=[json.loads(ln) for ln in identity.read_text("utf-8").splitlines()[-7:]][::-1]
               if identity.exists() else [])
    return web.json_response(out)


@ROUTES.post("/api/userbot/code")
async def userbot_code(request: web.Request):
    """Step 1 of the Telegram account's login: Telegram sends a code to the account's own app or SMS."""
    ub = request.app["core"].userbot
    phone = str((await request.json()).get("phone", "")).replace(" ", "")
    if not ub:
        raise web.HTTPConflict(reason="save TELEGRAM_API_ID and TELEGRAM_API_HASH first")
    if not re.fullmatch(r"\+\d{8,15}", phone):
        raise web.HTTPBadRequest(reason="the account's number with country code, like +5591999999999")
    try:
        return web.json_response({"status": await ub.send_code(phone)})
    except Exception as e:
        raise web.HTTPBadRequest(reason=f"Telegram: {e}")


@ROUTES.post("/api/userbot/login")
async def userbot_login(request: web.Request):
    """Step 2: the code Telegram sent, and the two-step verification password if the account has one."""
    ub = request.app["core"].userbot
    body = await request.json()
    if not ub:
        raise web.HTTPConflict(reason="save TELEGRAM_API_ID and TELEGRAM_API_HASH first")
    try:
        return web.json_response({"status": await ub.sign_in(str(body.get("code", "")).strip(),
                                                             str(body.get("password", "")))})
    except Exception as e:
        raise web.HTTPBadRequest(reason=f"Telegram: {e}")


@ROUTES.post("/api/anilist/disconnect")
async def anilist_disconnect(request: web.Request):
    core = request.app["core"]
    config.set_secret("ANILIST_TOKEN", "")
    await core.reload_mcp()
    return web.json_response(anilist_auth.status(core.cfg))


@ROUTES.get("/api/enroll")
async def enroll_status(request: web.Request):
    voice = request.app["core"].voice
    return web.json_response(voice.enrollment() if voice else {"active": False, "enrolled": False})


@ROUTES.post("/api/enroll")
async def enroll_start(request: web.Request):
    """SPK-01: the next ten speech segments at the desk mic become the voiceprint."""
    voice = request.app["core"].voice
    if not voice:
        raise web.HTTPConflict(reason="voice session not running")
    try:
        return web.json_response(voice.start_enrollment())
    except RuntimeError as e:
        raise web.HTTPConflict(reason=str(e))


@ROUTES.post("/api/echo-test")
async def echo_test(request: web.Request):
    """AEC-01 (approximate): a chirp through the persona's voice, measured at the desk mic."""
    voice = request.app["core"].voice
    if not voice:
        raise web.HTTPConflict(reason="voice session not running")
    try:
        return web.json_response(await voice.echo_test())
    except RuntimeError as e:
        raise web.HTTPConflict(reason=str(e))


@ROUTES.post("/webhook/{source}")
async def webhook(request: web.Request):
    """An event from another program (Home Assistant, n8n, a script, a CI job...): the persona decides whether
    you need to know and tells you wherever you are (notify). Answers 202 at once; the work runs in the background."""
    core = request.app["core"]
    source = request.match_info["source"][:64]
    body = (await request.read())[:32_000].decode("utf-8", "replace")
    if source == "pluggy":  # bank sync events: they only reveal Item IDs, nothing for the agent to read
        from ah.agent import money

        with contextlib.suppress(ValueError):
            money.on_webhook(json.loads(body))
        return web.json_response({"ok": True})
    tid = await core.jobs.webhook(source, body)
    return web.json_response({"accepted": tid}, status=202)


@ROUTES.get("/api/harness")
async def harness_state(request: web.Request):
    """6.23: pending rule proposals, lessons, and the last tune."""
    from ah.agent import harness

    stamp = harness.DIR / "last_run"
    core = request.app["core"]
    n = core.agent.db.execute("SELECT COUNT(*), SUM(flags != '') FROM traces WHERE ts > ?", (time.time() - 86400,)).fetchone()
    return web.json_response({
        "proposals": harness.pending(), "running": bool(core.tuning and not core.tuning.done()),
        "lessons": harness.LESSONS.read_text("utf-8") if harness.LESSONS.exists() else "",
        "last_run": stamp.read_text() if stamp.exists() else "", "traces_24h": n[0] or 0, "missed_24h": n[1] or 0})


@ROUTES.post("/api/harness/run")
async def harness_run(request: web.Request):
    from ah.agent import harness

    core = request.app["core"]
    if not (core.tuning and not core.tuning.done()):
        core.tuning = asyncio.create_task(harness.nightly(core))
    return web.json_response({"running": True}, status=202)


@ROUTES.post("/api/harness/{pid}")
async def harness_decide(request: web.Request):
    from ah.agent import harness

    body = await request.json()
    tool = next(t for t in harness.tools(request.app["core"]) if t.name == "harness_decide")
    ok, msg = await tool.fn(request.match_info["pid"], bool(body.get("accept")))
    if not ok:
        raise web.HTTPNotFound(reason=msg)
    return web.json_response({"message": msg})


@ROUTES.post("/phone")
async def phone_report(request: web.Request):
    """The phone's state: our own {place, lat, lon, battery, charging, activity, wifi, heart_rate, steps, sleeping}
    (Home Assistant, Tasker), or the apps' formats as they are: OwnTracks, HC Webhook (phone.from_apps). Same token
    as webhooks; OwnTracks sends it as the Basic-auth password."""
    body = await request.read()
    if len(body) > 2_000_000:  # HC Webhook batches up to 48 h of 1-minute heart-rate buckets
        raise web.HTTPRequestEntityTooLarge(max_size=2_000_000, actual_size=len(body))
    try:
        raw = json.loads(body or b"{}")
    except ValueError:
        raise web.HTTPBadRequest(reason="body must be JSON")
    if not isinstance(raw, dict):
        raise web.HTTPBadRequest(reason="body must be a JSON object")
    core = request.app["core"]
    # Which app sent what, never the values (location, health): enough to see a connector working or not.
    app = "owntracks" if "_type" in raw else "hc-webhook" if "app_version" in raw else request.query.get("source", "http")
    logger.info("phone: {} report: {}", app, ", ".join(
        f"{k}[{len(v)}]" if isinstance(v, list) else k for k, v in raw.items() if k not in ("timestamp", "app_version",
                                                                                              "timezone", "lat", "lon")))
    phone.update(core.cfg, raw, app)
    from ah import flow

    flow.emit("sense:phone", "context", f"{app}: {', '.join(k for k in raw if k not in ('lat', 'lon', 'timestamp'))[:120]}")
    if "_type" in raw:  # OwnTracks expects a JSON array back (other users' locations: none)
        return web.json_response([])
    return web.json_response(phone.state(core.cfg))


@ROUTES.get("/phone/ws")
async def phone_ws(request: web.Request):
    """The companion app (android/): one JSON object per message, same fields and token as POST /phone, held open so
    the phone and watch report the moment something changes instead of on a webhook's clock. ?source=phone|watch."""
    from ah import flow

    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024)
    await ws.prepare(request)
    core, source = request.app["core"], "ws-" + "".join(c for c in request.query.get("source", "app") if c.isalnum())[:12]
    logger.info("phone: {} connected", source)
    flow.emit("sense:phone", "context", f"{source} connected")
    last = 0.0
    live = LIVE[source] = {"since": time.time(), "last": time.time(), "connected": True, "fields": [], "count": 0}
    async for msg in ws:
        if msg.type != web.WSMsgType.TEXT:
            continue
        live["last"], live["count"] = time.time(), live["count"] + 1
        try:
            raw = json.loads(msg.data)
            if not isinstance(raw, dict):
                raise ValueError("not a JSON object")
            phone.update(core.cfg, raw, source)
            live["fields"] = sorted(set(live["fields"]) | set(raw))[:40]
            FEED.append({"ts": live["last"], "source": source, "raw": raw})
        except Exception as e:  # one bad message never drops the connection
            logger.warning("phone: {} bad message: {}", source, e)
            FEED.append({"ts": live["last"], "source": source, "error": str(e)[:120], "text": msg.data[:200]})
            continue
        if time.time() - last > 30:  # a heart rate every few seconds would flood the Flow view
            last = time.time()
            flow.emit("sense:phone", "context", f"{source}: {', '.join(k for k in raw if k not in ('lat', 'lon'))[:120]}")
    logger.info("phone: {} disconnected", source)
    live["connected"] = False
    return ws


LIVE: dict[str, dict] = {}  # companion app connections by source (ws-phone, ws-watch), for Settings
FEED: deque = deque(maxlen=300)  # the last messages as received, for Settings → Senses. In memory only


@ROUTES.get("/api/senses")
async def senses_feed(request: web.Request):
    """Settings → Senses: live connections and the recent websocket messages."""
    return web.json_response({"live": LIVE, "feed": list(FEED), "now": time.time()})


@ROUTES.get("/api/companion")
async def companion_state(request: web.Request):
    """Settings → Phone → Companion app: adb, the APK, devices adb sees, live connections and the settings sent."""
    from ah import companion

    cfg = request.app["core"].cfg
    return web.json_response({
        "adb": companion.adb(), "apk": companion.APK.is_file(), "devices": await companion.devices(),
        "live": LIVE, "url": companion.app_url(cfg), "token_set": bool(config.secret("WEBHOOK_TOKEN"))})


@ROUTES.post("/api/companion")
async def companion_action(request: web.Request):
    """{action: get_adb | pair | connect | install | configure, address?, code?, serial?}"""
    from ah import companion

    body, cfg = await request.json(), request.app["core"].cfg
    action = body.get("action")
    if action == "get_adb":
        return web.json_response({"ok": True, "said": f"adb ready: {await companion.get_tools()}"})
    if action == "pair":
        ok, said = await companion.pair(str(body.get("address", "")).strip(), str(body.get("code", "")).strip())
    elif action == "connect":
        ok, said = await companion.connect(str(body.get("address", "")).strip())
    elif action == "install":
        ok, said = await companion.install(str(body.get("serial", "")))
    elif action == "configure":
        ok, said = await companion.configure(str(body.get("serial", "")), companion.app_url(cfg),
                                             config.secret("WEBHOOK_TOKEN"), cfg.phone)
    else:
        raise web.HTTPBadRequest(reason="unknown action")
    said = " · ".join(line.strip() for line in said.splitlines() if line.strip()) or "adb failed"  # adb is chatty
    return web.json_response({"ok": True, "said": said} if ok else {"error": said}, status=200 if ok else 400)


@ROUTES.get("/api/avatars")
async def avatars(request: web.Request):
    """VRM models in models/avatars (6.21 v2)."""
    d = request.app["core"].cfg.models_root / "avatars"
    return web.json_response(sorted(p.name for p in d.glob("*.vrm")) if d.exists() else [])


@ROUTES.get("/api/avatars/{name}")
async def avatar_file(request: web.Request):
    d = (request.app["core"].cfg.models_root / "avatars").resolve()
    p = (d / request.match_info["name"]).resolve()
    if p.parent != d or p.suffix.lower() != ".vrm" or not p.exists():  # no path tricks, only .vrm files there
        raise web.HTTPNotFound(reason="no such avatar")
    return web.FileResponse(p)


@ROUTES.get("/api/jobs")
async def jobs(request: web.Request):
    core = request.app["core"]
    return web.json_response({"jobs": await core.jobs.list_jobs(), "tasks": await core.jobs.tasks_status()})


@ROUTES.post("/api/memory/tidy")
async def memory_tidy(request: web.Request):
    """Settings → Tidy memory: the same daily tidy, now. What it removed (files are backed up first)."""
    from ah.agent import tidy

    return web.json_response({"removed": await tidy.tidy(request.app["core"])})


@ROUTES.post("/api/control")
async def control(request: web.Request):
    """Tray and hotkeys (SUP-03/04) when they don't go through the room: mute, unmute, stop, new_conversation."""
    cmd = (await request.json()).get("cmd", "")
    return web.json_response(await request.app["core"].control(cmd))


@ROUTES.post("/api/chat")
async def chat(request: web.Request):
    """UI text box channel: streams the reply as SSE `data:` lines."""
    core = request.app["core"]
    body = await request.json()
    text = str(body.get("text", "")).strip()
    if not text:
        raise web.HTTPBadRequest(reason="empty text")
    session = str(body.get("session") or "desktop-text")  # a separate conversation (tests, evals): its own history
    if not re.fullmatch(r"[a-z0-9-]{1,40}", session):
        raise web.HTTPBadRequest(reason="session: lowercase letters, digits and dashes")
    resp = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Access-Control-Allow-Origin": request.headers.get("Origin", "*"),
        }
    )
    await resp.prepare(request)
    # aclosing: a closed browser tab cancels this handler; the run must not keep the session lock.
    # "voice": the spoken channel's prompt and rules, for evals (scripts/persona_eval.py); nothing is said aloud.
    channel = "voice" if body.get("channel") == "voice" else "text"
    # Eval sessions are dry: read tools only, nothing remembered or learned (core._run).
    dry = bool(body.get("dry")) or session.startswith(("eval", "pe-"))
    async with contextlib.aclosing(core.agent.run(session, text, channel, dry=dry)) as events:
        async for ev in events:
            await resp.write(
                f"data: {json.dumps({'type': ev.type, 'text': ev.text, **ev.data})}\n\n".encode()
            )
    return resp


@ROUTES.post("/api/eval/line")
async def eval_line(request: web.Request):
    """One completion with a given system prompt, no tools and no history: the baselines and judge of
    scripts/persona_eval.py. Behind the same token as /api/chat, which already drives the model."""
    body = await request.json()
    prompt = str(body.get("prompt", "")).strip()[:8000]
    if not prompt:
        raise web.HTTPBadRequest(reason="empty prompt")
    history = [{"role": "assistant" if m.get("role") == "assistant" else "user", "content": str(m.get("content", ""))[:4000]}
               for m in body.get("history", [])[-30:] if isinstance(m, dict)]
    text = await request.app["core"].agent.one_line(
        prompt, channel="eval", max_tokens=max(1, min(int(body.get("max_tokens", 200)), 600)),
        system=str(body.get("system", ""))[:30000] or "You are a helpful assistant.",
        temperature=float(body.get("temperature", 1.0)), history=history)
    return web.json_response({"text": text})


@ROUTES.post("/api/eval/decide")
async def eval_decide(request: web.Request):
    """The decision model's P(yes) for named questions over a text (agent/decide.py): the evals use ah-core's own
    instance, one copy on the GPU. {} while it isn't up."""
    from ah.agent import decide
    body = await request.json()
    qs = {str(k)[:40]: str(v)[:500] for k, v in (body.get("questions") or {}).items()} or None
    out = await asyncio.to_thread(decide.ask, str(body.get("text", ""))[:4000], qs, float(body.get("timeout", 5)))
    return web.json_response({"answers": out, "running": decide.running()})


# --- personas and voices --------------------------------------------------------------------------

PERSONA_EDITABLE = ("name", "description", "voice", "pocket_stock_voice", "kokoro_voices", "name_aliases", "color", "soul", "bond",
                    "voice_style", "model")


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
    if pid == core.persona.id:  # edits to the active persona apply now (and write its lines, if it has none)
        await core.activate_persona(pid)
    elif core.llm_status == "loaded":  # configured for the first time: its own unload-mode lines, once
        from ah.agent import phrases
        asyncio.create_task(phrases.ensure(core.agent, updated))
    return web.json_response(updated.model_dump())


# --- Settings → Profiles: the game watcher -----------------------------------------------------------------------
@ROUTES.get("/api/games")
async def games_get(request: web.Request):
    """What the watcher sees now, and the games it has seen (from the event log), for the watcher panel."""
    from pathlib import Path

    from ah.agent import desk

    core = request.app["core"]
    exe = await asyncio.to_thread(desk.foreground_exe)
    seen = [{"name": v, "last": ts, "times": n} for v, ts, n in core.agent.db.execute(
        "SELECT value, MAX(ts), COUNT(*) FROM events WHERE kind='game' AND value != 'none' GROUP BY value ORDER BY MAX(ts) DESC LIMIT 30")]
    return web.json_response({"profile": core.profile, "game": core.game, "foreground": Path(exe).name if exe else "",
                              "unloaded": core.unloaded_for, "seen": seen, **core.cfg.games.model_dump()})


# --- Settings → Profiles: the persona's own unload-mode lines (agent/phrases.py) ---------------------------------
@ROUTES.get("/api/phrases")
async def phrases_get(request: web.Request):
    from ah.agent import phrases

    core = request.app["core"]
    return web.json_response({"templates": core.cfg.phrases.model_dump(), "personas": [
        {"id": p.id, "name": p.name, "color": p.color, "lines": phrases.stored(p)} for p in persona_store.list_all()],
        "active": core.persona.id, "model": core.llm_status == "loaded"})


@ROUTES.put("/api/phrases/{pid}")
async def phrases_put(request: web.Request):
    """Hand-edited lines for one persona; `regenerate: true` asks the model to write them again."""
    from ah.agent import phrases

    core = request.app["core"]
    p = persona_store.load(request.match_info["pid"])
    body = await request.json()
    if body.get("regenerate"):
        if core.llm_status != "loaded":
            raise web.HTTPConflict(reason="the model isn't loaded right now")
        return web.json_response({"lines": await phrases.ensure(core.agent, p, force=True)})
    lines = {k: str(v).strip()[:240] for k, v in (body.get("lines") or {}).items() if k in phrases.KEYS}
    for k, v in lines.items():
        if v and not phrases.valid(getattr(core.cfg.phrases, k), v):
            raise web.HTTPBadRequest(reason=f"{k}: keep the template's placeholders ({{why}}, {{game}}) and one short line")
    phrases.save(p, lines)
    return web.json_response({"lines": phrases.stored(p)})


@ROUTES.put("/api/personas/{pid}/avatar")
async def persona_avatar_put(request: web.Request):
    """Body: a PNG or JPEG. The persona's picture on Discord and on its Telegram account."""
    core, pid = request.app["core"], request.match_info["pid"]
    try:
        p = persona_store.load(pid)
    except (FileNotFoundError, ValueError) as e:
        raise web.HTTPNotFound(reason=str(e))
    data = await request.read()
    ext = "png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "jpg" if data[:3] == b"\xff\xd8\xff" else ""
    if not ext:
        raise web.HTTPBadRequest(reason="a PNG or JPEG image")
    if len(data) > 8 * 2**20:
        raise web.HTTPBadRequest(reason="at most 8 MB (Discord's limit for avatars)")
    for old in (persona_store.PERSONAS / p.id).glob("avatar.*"):
        old.unlink()
    (persona_store.PERSONAS / p.id / f"avatar.{ext}").write_bytes(data)
    logger.info("persona {}: new picture ({} KB {})", p.id, len(data) // 1024, ext.upper())
    if pid == core.persona.id:
        core.push_profile(p)
    return web.json_response({"ok": True})


@ROUTES.get("/api/personas/{pid}/avatar")
async def persona_avatar_get(request: web.Request):
    if not (img := persona_store.avatar_of(persona_store.slug(request.match_info["pid"]))):
        raise web.HTTPNotFound(reason="no picture")
    return web.FileResponse(img)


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

    from ah.speech import tts_engine

    core = request.app["core"]
    d = core.cfg.models_root / "voices"
    clips = []
    for wav in sorted(d.glob("*.wav")) if d.exists() else []:
        if wav.name.endswith(".ref.wav") or wav.stem.rpartition(".")[2] in tts_engine.TAG_EMOTIONS:
            continue  # cut-down copies and per-emotion clips (<voice>.<emotion>.wav) aren't voices of their own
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


def make_public_app(core) -> web.Application:
    """What a tunnel may expose (hub.public_port, Docs/JARVIS.md §5): /phone and /webhook/<source> only, with the
    webhook token. Nothing else exists on this port, so a tunnel misrouted to it still can't reach the API."""
    app = web.Application(middlewares=[cors_and_auth], client_max_size=4 * 2**20)
    app["core"], app["token"], app["events"] = core, "", core.events  # "": the full API's token never works here
    app.router.add_post("/phone", phone_report)
    app.router.add_get("/phone/ws", phone_ws)
    app.router.add_post("/webhook/{source}", webhook)
    return app
