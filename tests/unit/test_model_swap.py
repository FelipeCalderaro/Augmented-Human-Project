"""Which model, when: the game model while gaming, else the persona's own, else the desk model; swaps only to
what's installed. And the models folder can live elsewhere."""
import asyncio
import types

from ah.config import Config
from ah.main import Core


def core_with(models, persona_model="", game_model=""):
    c = object.__new__(Core)
    c.cfg = Config()
    c.cfg.llm.game_model = game_model
    c.profile, c.llm_status = "desk", "loaded"
    c.agent = types.SimpleNamespace(model=c.cfg.llm.primary_model, persona=types.SimpleNamespace(id="kana", model=persona_model))
    c.events = types.SimpleNamespace(publish=lambda *a, **k: None)

    async def listed():
        return [{"id": m} for m in models]
    c.runtime = types.SimpleNamespace(kind="llama", models=listed)
    switched = []

    async def switch(m):
        switched.append(m)
        c.agent.model = m
    c.switch_model = switch
    return c, switched


def test_game_then_persona_then_desk_and_never_a_missing_model():
    desk = Config().llm.primary_model
    c, switched = core_with([desk, "qwen3.6-27b-q4_k_m", "qwen3.5-9b-q4_k_m"], "qwen3.6-27b-q4_k_m", "qwen3.5-9b-q4_k_m")
    assert asyncio.run(c.follow_model()) == "qwen3.6-27b-q4_k_m"  # the persona's own, at the desk
    c.profile = "game"
    assert asyncio.run(c.follow_model()) == "qwen3.5-9b-q4_k_m"  # a game: the light one
    assert asyncio.run(c.follow_model()) == ""  # already there: no reload
    c.profile = "desk"
    asyncio.run(c.follow_model())
    assert switched == ["qwen3.6-27b-q4_k_m", "qwen3.5-9b-q4_k_m", "qwen3.6-27b-q4_k_m"]
    c2, s2 = core_with([desk], persona_model="not-downloaded")
    assert asyncio.run(c2.follow_model()) == "" and s2 == []  # stays on what it has


def test_models_folder_can_move(tmp_path, monkeypatch):
    import pathlib

    from ah.models_manager import manager
    cfg = Config()
    assert cfg.llm_dir == cfg.models_root / "llm"
    cfg.llm.models_dir = str(tmp_path / "e")
    assert cfg.llm_dir == tmp_path / "e"
    cfg.paths.models_root = str(tmp_path / "f")  # one place: the chosen folder only, never two merged
    seen = []
    monkeypatch.setattr(pathlib.Path, "rglob", lambda self, pat: seen.append(self) or iter(()))
    monkeypatch.setattr(manager, "CACHE", tmp_path / "cache.json")
    manager.scan(cfg)
    assert seen == [tmp_path / "e"]


def test_gguf_header_reader_skips_the_vocabulary(tmp_path):
    """The fast reader: scalars, numeric arrays kept, string arrays (the vocabulary) skipped."""
    import struct

    from ah.models_manager import manager
    s = lambda x: struct.pack("<Q", len(x.encode())) + x.encode()  # noqa: E731
    kv = [(s("general.architecture") + struct.pack("<I", 8) + s("llama")),
          (s("llama.block_count") + struct.pack("<II", 4, 32)),
          (s("llama.attention.head_count_kv") + struct.pack("<IIQ", 9, 5, 3) + struct.pack("<3i", 8, 8, 1)),
          (s("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2) + s("hello") + s("world")),
          (s("general.file_type") + struct.pack("<II", 4, 15))]
    p = tmp_path / "m.gguf"
    p.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv)) + b"".join(kv))
    h = manager.read_header(p)
    assert h == {"general.architecture": "llama", "llama.block_count": 32, "llama.attention.head_count_kv": [8, 8, 1],
                 "tokenizer.ggml.tokens": None, "general.file_type": 15}
    meta = manager.read_metadata(p)
    assert meta["arch"] == "llama" and meta["quant"] == "Q4_K_M" and meta["kv"]["heads_kv"] == [8, 8, 1]


def test_hybrid_models_only_count_the_attention_layers_kv():
    """Qwen 3.5/3.6: every 4th layer has attention; the rest a small fixed state. Counting all 64 made 27B 'too large'."""
    from ah.models_manager import manager
    kv = {"layers": 64, "heads_kv": 4, "heads": 24, "embd": 5120, "k": 256, "v": 256, "k_swa": None, "v_swa": None,
          "window": None, "swa_pattern": None, "ssm": 6144 * 128}
    dense = manager.kv_gb({**kv, "attn_every": None, "ssm": 0}, 49152, "q8_0")
    hybrid = manager.kv_gb({**kv, "attn_every": 4}, 49152, "q8_0")
    assert 6.5 < dense < 7.2 and 2.0 < hybrid < 2.4  # a quarter of the KV + ~0.45 GB of recurrent state


def test_compaction_can_keep_only_the_summary(monkeypatch):
    import asyncio as aio

    from ah.agent.core import Agent
    a = object.__new__(Agent)
    a.cfg = Config()
    a.cfg.agent.keep_recent = 0
    a._compacting = set()
    saved = []
    a.db = types.SimpleNamespace(execute=lambda sql, args=(): saved.append(args))

    async def complete(prompt, max_tokens=0):
        assert "user: one" in prompt and "assistant: two" in prompt  # every message went into the summary
        return "they talked"
    a.complete = complete

    async def go():
        a._compact_later("k", "", [(1, "user", "one"), (2, "assistant", "two")])
        await aio.sleep(0.01)
    aio.run(go())
    assert saved == [("k", 2, "they talked")]


def test_mistral_style_templates_get_the_tools_first_so_the_prefix_caches():
    """Tools rendered before the LAST user message move every turn: nothing after the system prompt was cached."""
    import jinja2

    from ah.agent.core import slot
    from ah.models_manager import manager
    tpl = ("{%- set ns = namespace(append_tools_index=0, append_tools=false) %}"
           "{%- if (loop_messages|last)['role'] == 'tool' %}{%- set ns.append_tools = true %}{%- endif %}"
           "{%- for message in loop_messages %}{%- if message['role'] == 'user' %}"
           "{%- if has_tools and loop.last %}[TOOLS]{%- endif %}[U]{{ message['content'] }}"
           "{%- else %}[A]{{ message['content'] }}{%- endif %}{%- endfor %}")
    patched = manager.tools_first(tpl)
    render = lambda t, msgs: jinja2.Template(t).render(loop_messages=msgs, has_tools=True)  # noqa: E731
    one = [{"role": "user", "content": "hi"}]
    two = one + [{"role": "assistant", "content": "hello"}, {"role": "user", "content": "who?"}]
    assert not render(tpl, two).startswith(render(tpl, one))  # original: the prefix breaks
    assert render(patched, two).startswith(render(patched, one)) and render(patched, two).count("[TOOLS]") == 1
    assert manager.tools_first("{% for m in messages %}{{ m }}{% endfor %}") is None  # tools already first: untouched
    assert {slot("voice"), slot("telegram"), slot("background")} == {0, 1, 2}
