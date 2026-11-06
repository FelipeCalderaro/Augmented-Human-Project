"""Model manager (6.15): discovery, GGUF metadata, fit estimate, guard rails, presets.ini for the router.

Downloads (MM-02/03), quick check (MM-08) and delete (MM-09) come with Phase 3.
"""
from __future__ import annotations

import json
from pathlib import Path

from ah.config import DATA, Config

CACHE = DATA / "models_cache.json"
PRESETS = DATA / "llm" / "presets.ini"
BUDGET_GB = {"desk": 22.0, "game": 10.0}  # whole-system VRAM (Section 5)
OTHER_VRAM_GB = 0.15  # ah-ui renderer (5.1)
OVERHEAD_GB = 0.6  # MM-05
# IQ4_XS: Gemma-4-31B at IQ4_XS called the right tool 11 of 13 times, as Qwen3.8-27B did at Q4_K_M, and fits a 24 GB card
# where its Q4_K_M doesn't (scripts/persona_eval.py --tools, 2026-11-01).
OK_QUANTS = {"IQ4_XS", "Q4_K_M", "Q4_K_L", "Q5_0", "Q5_1", "Q5_K_S", "Q5_K_M", "Q6_K", "Q8_0", "F16", "BF16", "F32"}
KV_BYTES = {"f16": 2.0, "q8_0": 1.0625, "q4_0": 0.5625}


def model_id(path: Path) -> str:
    return path.stem.lower()


def vision_file(model: Path) -> Path | None:
    """The model's vision add-on: an mmproj-*.gguf in the same folder (what the GGUF repos ship beside the
    weights). ponytail: one per folder; two models sharing a folder would share it."""
    return next(iter(sorted(model.parent.glob("mmproj*.gguf"))), None)


def scan(cfg: Config) -> list[dict]:
    """MM-01: every .gguf under models\\llm (split GGUFs: first shard only), metadata cached by size+mtime."""
    # One place for language models: the folder you chose (llm.models_dir), else models\llm beside the install.
    # (TTS, ASR and voices stay beside the install, under models_root.)
    root = cfg.llm_dir
    root.mkdir(parents=True, exist_ok=True)
    cache = json.loads(CACHE.read_text("utf-8")) if CACHE.exists() else {}
    out = []
    seen = set()
    for path in sorted(root.rglob("*.gguf")):
        if "mmproj" in path.name.lower() or ("-of-" in path.stem and "-00001-of-" not in path.stem):
            continue
        if model_id(path) in seen:  # two copies of one model in subfolders: one preset (the router rejects duplicates)
            continue
        seen.add(model_id(path))
        st = path.stat()
        key = f"{path}|{st.st_size}|{st.st_mtime_ns}"
        if key not in cache or "attn_every" not in cache[key]["kv"]:  # older cache entries: read again
            cache[key] = read_metadata(path)
        meta = cache[key]
        mm = vision_file(path)
        out.append({"id": model_id(path), "path": str(path), "size_gb": round(_total_size(path) / 1e9, 2),
                    "vision": str(mm) if mm else "", **meta,
                    **fit(meta, _total_size(path), cfg.llm.primary_ctx, cfg.llm.kv_cache)})
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cache, indent=1), "utf-8")
    return out


_SCALAR = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


def read_header(path: Path) -> dict:
    """The GGUF key/value header, read straight from the file. gguf.GGUFReader parses the whole vocabulary (262k
    strings for Gemma) to get here: 9-23 s a model on this PC, and six models outlasted the Models tab. String
    arrays (the vocabulary) are skipped, numeric arrays (per-layer head counts) kept. ponytail: hand-rolled, the
    GGUF v3 layout; back to GGUFReader if a new format version breaks it."""
    import struct

    out: dict = {}
    with open(path, "rb") as f:
        rd = lambda fmt: struct.unpack("<" + fmt, f.read(struct.calcsize("<" + fmt)))[0]  # noqa: E731
        string = lambda: f.read(rd("Q")).decode("utf-8", "replace")  # noqa: E731
        if f.read(4) != b"GGUF":
            raise ValueError("not a GGUF file")
        rd("I")  # version
        rd("Q")  # tensors
        for _ in range(rd("Q")):
            key, t = string(), rd("I")
            if t == 8:
                out[key] = string()
            elif t == 9:
                et, n = rd("I"), rd("Q")
                if et == 8:  # strings: skip each by its length
                    for _ in range(n):
                        f.seek(rd("Q"), 1)
                    out[key] = None
                elif et in _SCALAR:
                    out[key] = list(struct.unpack(f"<{n}{_SCALAR[et]}", f.read(n * struct.calcsize(_SCALAR[et]))))
                else:
                    raise ValueError(f"nested array in {key}")
            else:
                out[key] = rd(_SCALAR[t])
    return out


def read_metadata(path: Path) -> dict:
    """MM-04 + MM-11, from the GGUF header."""
    import gguf

    r = read_header(path)

    def field(name, default=None):
        return r.get(name, default) if name in r else default

    arch = field("general.architecture", "unknown")
    ftype = field("general.file_type")
    try:
        quant = gguf.LlamaFileType(ftype).name.removeprefix("MOSTLY_") if ftype is not None else "unknown"
    except ValueError:
        quant = str(ftype)
    a = lambda k, d=None: field(f"{arch}.{k}", d)
    return {
        "arch": arch,
        "name": field("general.name", path.stem),
        "size_label": field("general.size_label", ""),
        "quant": quant,
        "context_length": a("context_length", 0),
        "has_chat_template": "tokenizer.chat_template" in r,
        "supported": arch in set(gguf.MODEL_ARCH_NAMES.values()),
        "kv": {"layers": a("block_count", 0), "heads_kv": a("attention.head_count_kv", 0),
               "heads": a("attention.head_count", 1), "embd": a("embedding_length", 0),
               "k": a("attention.key_length"), "v": a("attention.value_length"),
               "k_swa": a("attention.key_length_swa"), "v_swa": a("attention.value_length_swa"),
               "window": a("attention.sliding_window"), "swa_pattern": a("attention.sliding_window_pattern"),
               "attn_every": a("full_attention_interval"), "ssm": (a("ssm.inner_size") or 0) * (a("ssm.state_size") or 0)},
    }


def kv_gb(kv: dict, ctx: int, cache_type: str) -> float:
    layers = kv["layers"] or 0
    heads_kv = kv["heads_kv"] if isinstance(kv["heads_kv"], list) else [kv["heads_kv"]] * layers
    head_dim = (kv["embd"] or 0) // max(kv["heads"] if isinstance(kv["heads"], int) else max(kv["heads"]), 1)
    pattern = kv["swa_pattern"] if isinstance(kv["swa_pattern"], list) else [bool(kv["window"])] * layers
    every = kv.get("attn_every") or 1  # hybrid models (Qwen 3.5/3.6): only every Nth layer has attention and a KV cache
    total, state = 0.0, 0.0
    for i in range(layers):
        if (i + 1) % every:
            state += kv.get("ssm", 0) * 4 * SLOTS  # the rest keep a small fixed recurrent state per slot (f32), not per token
            continue
        swa = i < len(pattern) and pattern[i] and kv["window"]
        k = (kv["k_swa"] if swa and kv["k_swa"] else kv["k"]) or head_dim
        v = (kv["v_swa"] if swa and kv["v_swa"] else kv["v"]) or head_dim
        tokens = min(ctx, kv["window"]) if swa else ctx
        total += heads_kv[i] * (k + v) * tokens
    return (total * KV_BYTES.get(cache_type, 2.0) + state) / 1e9


def fit(meta: dict, size_bytes: int, ctx: int, cache_type: str) -> dict:
    """MM-05 and MM-06."""
    need = size_bytes / 1e9 + kv_gb(meta["kv"], ctx, cache_type) + OVERHEAD_GB
    label = "Fits Game" if need + OTHER_VRAM_GB <= BUDGET_GB["game"] else \
        "Fits Desk" if need + OTHER_VRAM_GB <= BUDGET_GB["desk"] else "Too large"
    tools_ok = meta["has_chat_template"] and (meta["quant"] in OK_QUANTS or
                                              (meta["quant"] == "Q4_0" and "qat" in meta["name"].lower()))
    return {"vram_gb": round(need, 2), "fit": label, "tools_ok": tools_ok,
            "label": None if not meta["supported"] else None if tools_ok else "chat only, not for tools"}


SLOTS = 3  # voice, conversations (text, Telegram, Discord), background work: each keeps its own cached prompt


def tools_first(template: str) -> str | None:
    """Mistral's template puts the tool list ([AVAILABLE_TOOLS], ~15k tokens of our 75 tools) before the LAST user
    message, so it moves every turn: the whole block and all after it were read again on every request (5.8 s before
    a word). Patched to come once, before the first user message, right after the system prompt: system + tools +
    persona become one fixed prefix the server keeps cached. None when the template already does that."""
    import re

    if not re.search(r"if\s+has_tools\s+and\s+loop\.last", template):
        return None
    t = re.sub(r"namespace\(\s*append_tools_index\s*=\s*0\s*,\s*append_tools\s*=\s*false\s*\)",
               "namespace(append_tools_index=0, append_tools=false, tools_done=false)", template)
    t = re.sub(r"\{%-?\s*if\s+has_tools\s+and\s+loop\.last\s*-?%\}",
               "{%- if has_tools and not ns.tools_done %}{%- set ns.tools_done = true %}", t)
    # and never again after a tool result (the template re-appended them to the last plain assistant turn)
    t = re.sub(r"\{%-?\s*if\s+\(loop_messages\s*\|\s*last\)\s*\[\s*'role'\s*\]\s*==\s*'tool'\s*-?%\}", "{%- if false %}", t)
    return t if "tools_done = true" in t else None


def write_presets(cfg: Config, models: list[dict]) -> Path:
    """6.14: one router preset per model; the primary gets the Desk/Game context and KV settings (MM-07)."""
    lines = []
    PRESETS.parent.mkdir(parents=True, exist_ok=True)
    for m in models:
        if not m["supported"]:
            continue
        ctx = cfg.llm.worker_ctx if m["id"] == cfg.llm.worker_model.lower() else cfg.llm.primary_ctx
        template = []
        try:
            if patched := tools_first(read_header(Path(m["path"])).get("tokenizer.chat_template") or ""):
                f = PRESETS.parent / f"{m['id']}.jinja"
                f.write_text(patched, "utf-8")
                template = [f"chat-template-file = {f}"]
        except (OSError, ValueError):
            pass  # its own template, uncached tools: slower, still correct
        if m.get("vision"):  # it can see: photos sent to it, scanned pages (documents.see)
            template += [f"mmproj = {m['vision']}"] + ([] if cfg.llm.vision_on_gpu else ["no-mmproj-offload = true"])
        lines += [f"[{m['id']}]", f"model = {m['path']}", "n-gpu-layers = 999", f"ctx-size = {ctx}",
                  f"parallel = {SLOTS}", "kv-unified = true", "flash-attn = on", *template,
                  f"cache-type-k = {cfg.llm.kv_cache}", f"cache-type-v = {cfg.llm.kv_cache}",
                  "jinja = true", "cache-reuse = 256",
                  # System RAM: LM Studio's 32 context checkpoints per slot and llama.cpp's 8 GB host prompt
                  # cache held 21 GB of a 24 GB PC (2026-10-23: paging, ah-core restarts). Bounded here.
                  "ctx-checkpoints = 4", "cache-ram = 2048",
                  # The weights live on the GPU: memory-mapping the file kept 6.6 GB of it in RAM for nothing; read
                  # once instead, 1.3 GB, same 6 s load (measured 2026-10-25, Gemma 12B QAT).
                  "load-mode = none",
                  f"threads = {cfg.llm.cpu_threads}", f"threads-batch = {cfg.llm.cpu_threads}",
                  f"poll = {cfg.llm.poll}", ""]
    PRESETS.parent.mkdir(parents=True, exist_ok=True)
    PRESETS.write_text("\n".join(lines), "utf-8")
    return PRESETS


def _total_size(path: Path) -> int:
    if "-00001-of-" in path.stem:
        prefix = path.stem.split("-00001-of-")[0]
        return sum(p.stat().st_size for p in path.parent.glob(prefix + "-*-of-*.gguf"))
    return path.stat().st_size
