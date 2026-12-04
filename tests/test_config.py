"""Unit tests for Config loading, default merging, creation, and persistence."""

import json
from stealthapp.core.config import Config, DEFAULTS


def test_missing_file_is_generated_with_defaults(tmp_path):
    cfg_path = tmp_path / "missing_config.json"
    assert not cfg_path.exists()

    cfg = Config(str(cfg_path))
    assert cfg_path.exists()

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    for key in ("opacity", "ollama_model", "vision_mode", "whisper_device", "presets"):
        assert cfg.get(key) == DEFAULTS[key]
        assert saved[key] == DEFAULTS[key]


def test_default_merging_preserves_overrides_and_fills_missing(tmp_path):
    cfg_path = tmp_path / "partial.json"
    cfg_path.write_text(json.dumps({"opacity": 0.75, "ollama_model": "qwen2.5"}), encoding="utf-8")

    cfg = Config(str(cfg_path))
    assert cfg.get("opacity") == 0.75
    assert cfg.get("ollama_model") == "qwen2.5"
    assert cfg.get("vision_mode") == DEFAULTS["vision_mode"]
    assert cfg.get("max_context_chars") == DEFAULTS["max_context_chars"]


def test_set_and_set_many_persist_across_reloads(tmp_path):
    cfg_path = tmp_path / "persist.json"
    cfg = Config(str(cfg_path))
    cfg.set("opacity", 0.55)
    cfg.set_many({"overlay_width": 520, "overlay_height": 810})

    reloaded = Config(str(cfg_path))
    assert reloaded.get("opacity") == 0.55
    assert reloaded.get("overlay_width") == 520
    assert reloaded.get("overlay_height") == 810


def test_corrupt_json_falls_back_to_defaults(tmp_path):
    cfg_path = tmp_path / "corrupt.json"
    cfg_path.write_text("{not valid json", encoding="utf-8")

    cfg = Config(str(cfg_path))
    assert cfg.get("opacity") == DEFAULTS["opacity"]
    assert cfg.get("ai_engine") == "ollama"
