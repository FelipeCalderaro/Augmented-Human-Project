"""Model fit (MM-05/06): KV cache size with sliding-window layers, budget labels, tool readiness."""
from ah.models_manager import manager


def kv(**over):
    base = {"layers": 10, "heads_kv": 4, "heads": 16, "embd": 2048, "k": None, "v": None, "k_swa": None,
            "v_swa": None, "window": 0, "swa_pattern": None}
    return {**base, **over}


def test_kv_size_and_sliding_window():
    full = manager.kv_gb(kv(), 8192, "f16")
    assert abs(full - 10 * 4 * (128 + 128) * 8192 * 2 / 1e9) < 1e-9  # head_dim 2048/16
    assert manager.kv_gb(kv(), 8192, "q8_0") < full  # quantized cache is smaller
    swa = manager.kv_gb(kv(window=1024, swa_pattern=[True] * 9 + [False]), 8192, "f16")
    assert swa < full / 4  # 9 of 10 layers only keep the window


def meta(quant="Q4_K_M", name="m", template=True):
    return {"kv": kv(), "quant": quant, "name": name, "has_chat_template": template, "supported": True}


def test_fit_labels_and_tools():
    small = manager.fit(meta(), 2_000_000_000, 4096, "q8_0")
    huge = manager.fit(meta(), 40_000_000_000, 4096, "q8_0")
    assert small["fit"] == "Fits Game" and huge["fit"] == "Too large"
    assert small["tools_ok"] and small["label"] is None
    assert not manager.fit(meta(template=False), 1, 4096, "q8_0")["tools_ok"]
    assert manager.fit(meta("Q4_0", "gemma-4-12b-it-qat"), 1, 4096, "q8_0")["tools_ok"]  # QAT Q4_0 is fine
    assert manager.fit(meta("Q2_K"), 1, 4096, "q8_0")["label"] == "chat only, not for tools"


def test_presets_bound_system_ram_and_keep_two_slots(tmp_path, monkeypatch):
    """Regression: LM Studio's llama-server held 21 GB of RAM (32 checkpoints a slot, 8 GB prompt cache) and the
    PC paged until ah-core was restarted. Our router's presets cap both, never pin memory, and keep 2 slots
    (voice in its own, AG-09)."""
    from ah.config import Config
    monkeypatch.setattr(manager, "PRESETS", tmp_path / "presets.ini")
    text = manager.write_presets(Config(), [{"id": "g", "path": "g.gguf", "supported": True}]).read_text("utf-8")
    for line in ("parallel = 2", "ctx-checkpoints = 4", "cache-ram = 2048", "cache-reuse = 256", "load-mode = none"):
        assert line in text
    assert "mlock" not in text
