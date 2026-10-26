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
OK_QUANTS = {"Q4_K_M", "Q4_K_L", "Q5_0", "Q5_1", "Q5_K_S", "Q5_K_M", "Q6_K", "Q8_0", "F16", "BF16", "F32"}
KV_BYTES = {"f16": 2.0, "q8_0": 1.0625, "q4_0": 0.5625}


def model_id(path: Path) -> str:
    return path.stem.lower()


def scan(cfg: Config) -> list[dict]:
    """MM-01: every .gguf under models\\llm (split GGUFs: first shard only), metadata cached by size+mtime."""
    root = cfg.models_root / "llm"
    root.mkdir(parents=True, exist_ok=True)
    cache = json.loads(CACHE.read_text("utf-8")) if CACHE.exists() else {}
    out = []
    for path in sorted(root.rglob("*.gguf")):
        if "mmproj" in path.name.lower() or ("-of-" in path.stem and "-00001-of-" not in path.stem):
            continue
        st = path.stat()
        key = f"{path}|{st.st_size}|{st.st_mtime_ns}"
        if key not in cache:
            cache[key] = read_metadata(path)
        meta = cache[key]
        out.append({"id": model_id(path), "path": str(path), "size_gb": round(_total_size(path) / 1e9, 2), **meta,
                    **fit(meta, _total_size(path), cfg.llm.primary_ctx, cfg.llm.kv_cache)})
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cache, indent=1), "utf-8")
    return out


def read_metadata(path: Path) -> dict:
    """MM-04 + MM-11, from the GGUF header."""
    import gguf

    r = gguf.GGUFReader(str(path))

    def field(name, default=None):
        f = r.fields.get(name)
        return f.contents() if f is not None else default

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
        "has_chat_template": "tokenizer.chat_template" in r.fields,
        "supported": arch in set(gguf.MODEL_ARCH_NAMES.values()),
        "kv": {"layers": a("block_count", 0), "heads_kv": a("attention.head_count_kv", 0),
               "heads": a("attention.head_count", 1), "embd": a("embedding_length", 0),
               "k": a("attention.key_length"), "v": a("attention.value_length"),
               "k_swa": a("attention.key_length_swa"), "v_swa": a("attention.value_length_swa"),
               "window": a("attention.sliding_window"), "swa_pattern": a("attention.sliding_window_pattern")},
    }


def kv_gb(kv: dict, ctx: int, cache_type: str) -> float:
    layers = kv["layers"] or 0
    heads_kv = kv["heads_kv"] if isinstance(kv["heads_kv"], list) else [kv["heads_kv"]] * layers
    head_dim = (kv["embd"] or 0) // max(kv["heads"] if isinstance(kv["heads"], int) else max(kv["heads"]), 1)
    pattern = kv["swa_pattern"] if isinstance(kv["swa_pattern"], list) else [bool(kv["window"])] * layers
    total = 0.0
    for i in range(layers):
        swa = i < len(pattern) and pattern[i] and kv["window"]
        k = (kv["k_swa"] if swa and kv["k_swa"] else kv["k"]) or head_dim
        v = (kv["v_swa"] if swa and kv["v_swa"] else kv["v"]) or head_dim
        tokens = min(ctx, kv["window"]) if swa else ctx
        total += heads_kv[i] * (k + v) * tokens
    return total * KV_BYTES.get(cache_type, 2.0) / 1e9


def fit(meta: dict, size_bytes: int, ctx: int, cache_type: str) -> dict:
    """MM-05 and MM-06."""
    need = size_bytes / 1e9 + kv_gb(meta["kv"], ctx, cache_type) + OVERHEAD_GB
    label = "Fits Game" if need + OTHER_VRAM_GB <= BUDGET_GB["game"] else \
        "Fits Desk" if need + OTHER_VRAM_GB <= BUDGET_GB["desk"] else "Too large"
    tools_ok = meta["has_chat_template"] and (meta["quant"] in OK_QUANTS or
                                              (meta["quant"] == "Q4_0" and "qat" in meta["name"].lower()))
    return {"vram_gb": round(need, 2), "fit": label, "tools_ok": tools_ok,
            "label": None if not meta["supported"] else None if tools_ok else "chat only, not for tools"}


def write_presets(cfg: Config, models: list[dict]) -> Path:
    """6.14: one router preset per model; the primary gets the Desk/Game context and KV settings (MM-07)."""
    lines = []
    for m in models:
        if not m["supported"]:
            continue
        ctx = cfg.llm.worker_ctx if m["id"] == cfg.llm.worker_model.lower() else cfg.llm.primary_ctx
        lines += [f"[{m['id']}]", f"model = {m['path']}", "n-gpu-layers = 999", f"ctx-size = {ctx}",
                  "parallel = 2", "kv-unified = true", "flash-attn = on",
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
