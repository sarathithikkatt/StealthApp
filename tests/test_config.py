"""Unit tests for Config loading, default merging, creation, and persistence."""

import json
from stealthapp.core.config import Config, DEFAULTS


def test_missing_file_is_generated_with_defaults(tmp_path):
    cfg_path = tmp_path / "missing_config.json"
    assert not cfg_path.exists()

    cfg = Config(str(cfg_path))
    assert cfg_path.exists()

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    for key in ("opacity", "ollama_model", "vision_mode", "whisper_model", "whisper_device", "presets"):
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


def test_non_dict_json_falls_back_to_defaults(tmp_path):
    for raw in ("[]", "null", '"just a string"', "42"):
        cfg_path = tmp_path / "nondict.json"
        cfg_path.write_text(raw, encoding="utf-8")
        cfg = Config(str(cfg_path))
        assert cfg.get("opacity") == DEFAULTS["opacity"]
        assert cfg.get("whisper_model") == "base"


def test_deepcopy_isolates_nested_defaults_across_instances(tmp_path):
    cfg1 = Config(str(tmp_path / "c1.json"))
    cfg2 = Config(str(tmp_path / "c2.json"))

    presets1 = cfg1.get("presets")
    presets1["General"]["temperature"] = 0.99

    assert DEFAULTS["presets"]["General"]["temperature"] == 0.3
    assert cfg2.get("presets")["General"]["temperature"] == 0.3


def test_get_preserves_explicit_null_and_falsy_values(tmp_path):
    cfg_path = tmp_path / "falsy.json"
    cfg_path.write_text(
        json.dumps({
            "audio_device_index": None,
            "audio_enabled": False,
            "overlay_x": 0,
            "openai_api_key": "",
        }),
        encoding="utf-8",
    )
    cfg = Config(str(cfg_path))
    assert cfg.get("audio_device_index", 5) is None
    assert cfg.get("audio_enabled", True) is False
    assert cfg.get("overlay_x", 20) == 0
    assert cfg.get("openai_api_key", "fallback") == ""
    assert cfg.get("nonexistent_key", "custom_fallback") == "custom_fallback"


def test_utf8_persistence_and_default_presets_integrity(tmp_path):
    cfg_path = tmp_path / "utf8.json"
    cfg = Config(str(cfg_path))
    prompt = "Respond concisely — edge cases & O(n log n) complexity ✓"
    cfg.set("ollama_system_prompt", prompt)

    reloaded = Config(str(cfg_path))
    assert reloaded.get("ollama_system_prompt") == prompt
    for name, preset in DEFAULTS["presets"].items():
        assert isinstance(name, str) and name
        assert isinstance(preset.get("system_prompt"), str) and preset["system_prompt"]
        assert isinstance(preset.get("temperature"), (int, float))
