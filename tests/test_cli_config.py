import json

import pytest
from click.testing import CliRunner

from decant import __version__
from decant.cli import main


@pytest.fixture
def patched_paths(tmp_path, monkeypatch):
    """Redirect config and cache paths into tmp_path for the duration of a test."""
    cfg_path = tmp_path / "config.yaml"
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr("decant.cli.CONFIG_PATH", cfg_path)
    monkeypatch.setattr("decant.cli.CACHE_DIR", cache_dir)
    monkeypatch.setattr("decant.config.CONFIG_PATH", cfg_path)
    monkeypatch.setattr("decant.config.CACHE_DIR", cache_dir)
    return cfg_path, cache_dir


def test_version_prints_json():
    runner = CliRunner()
    result = runner.invoke(main, ["version"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["version"] == __version__
    assert payload["config_path"].endswith("config.yaml")
    assert payload["cache_dir"].endswith("cache")


def test_config_interactive_writes_file(patched_paths, monkeypatch):
    cfg_path, cache_dir = patched_paths
    monkeypatch.setattr(
        "decant.cli._list_ollama_models", lambda host: ["qwen3:32b", "qwen3:8b"]
    )

    # Prompts: email, provider (default ollama), ollama host, model, fast model (skip), cache TTL, brave key.
    result = CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\nhttp://localhost:11434\nqwen3:32b\n\n24\n\n",
    )
    assert result.exit_code == 0, result.output
    text = cfg_path.read_text()
    assert "alice@example.com" in text
    assert "fast_model: null" in text
    assert cache_dir.is_dir()


def test_config_re_prompts_on_bad_email(patched_paths, monkeypatch):
    monkeypatch.setattr("decant.cli._list_ollama_models", lambda host: [])

    result = CliRunner().invoke(
        main,
        ["config"],
        input="not-an-email\nalice@example.com\n\nhttp://localhost:11434\nqwen3:32b\n\n24\n\n",
    )
    assert result.exit_code == 0, result.output
    assert "Not a plausible email" in result.output


def test_config_persists_brave_api_key(patched_paths, monkeypatch):
    cfg_path, _ = patched_paths
    monkeypatch.setattr("decant.cli._list_ollama_models", lambda host: ["qwen3:32b"])

    result = CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\nhttp://localhost:11434\nqwen3:32b\n\n24\nbrv-abc123\n",
    )
    assert result.exit_code == 0, result.output
    assert "brv-abc123" in cfg_path.read_text()


def test_config_rerun_keeps_brave_api_key(patched_paths, monkeypatch):
    cfg_path, _ = patched_paths
    monkeypatch.setattr("decant.cli._list_ollama_models", lambda host: ["qwen3:32b"])

    CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\nhttp://localhost:11434\nqwen3:32b\n\n24\nbrv-abc123\n",
    )
    assert "brv-abc123" in cfg_path.read_text()

    result = CliRunner().invoke(main, ["config"], input="\n\n\n\n\n\n\n")
    assert result.exit_code == 0, result.output
    assert "brv-abc123" in cfg_path.read_text()
    assert "press Enter to keep" in result.output


def test_config_rerun_without_brave_key_does_not_loop(patched_paths, monkeypatch):
    cfg_path, _ = patched_paths
    monkeypatch.setattr("decant.cli._list_ollama_models", lambda host: ["qwen3:32b"])

    CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\nhttp://localhost:11434\nqwen3:32b\n\n24\n\n",
    )

    result = CliRunner().invoke(main, ["config"], input="\n\n\n\n\n\n\n")
    assert result.exit_code == 0, result.output
    assert "brave_api_key: null" in cfg_path.read_text()


def test_config_rerun_replaces_brave_api_key_when_new_value_entered(
    patched_paths, monkeypatch
):
    cfg_path, _ = patched_paths
    monkeypatch.setattr("decant.cli._list_ollama_models", lambda host: ["qwen3:32b"])

    CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\nhttp://localhost:11434\nqwen3:32b\n\n24\nbrv-old\n",
    )

    result = CliRunner().invoke(main, ["config"], input="\n\n\n\n\n\nbrv-new\n")
    assert result.exit_code == 0, result.output
    contents = cfg_path.read_text()
    assert "brv-new" in contents
    assert "brv-old" not in contents


def test_config_persists_fast_model_when_provided(patched_paths, monkeypatch):
    cfg_path, _ = patched_paths
    monkeypatch.setattr(
        "decant.cli._list_ollama_models", lambda host: ["qwen3:32b", "qwen3:8b"]
    )

    result = CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\nhttp://localhost:11434\nqwen3:32b\nqwen3:8b\n24\n\n",
    )
    assert result.exit_code == 0, result.output
    assert "fast_model: qwen3:8b" in cfg_path.read_text()


def test_config_announces_fast_default_when_fast_model_set(
    patched_paths, monkeypatch
):
    """Issue #23: callers configuring fast_model should learn that summary mode
    now defaults to the fast tier, with --accurate as the opt-in for the
    previous behavior."""
    monkeypatch.setattr(
        "decant.cli._list_ollama_models", lambda host: ["qwen3:32b", "qwen3:8b"]
    )

    result = CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\nhttp://localhost:11434\nqwen3:32b\nqwen3:8b\n24\n\n",
    )
    assert result.exit_code == 0, result.output
    assert "default to the fast tier" in result.output
    assert "--accurate" in result.output


def test_config_no_fast_default_note_when_fast_model_unset(
    patched_paths, monkeypatch
):
    monkeypatch.setattr("decant.cli._list_ollama_models", lambda host: ["qwen3:32b"])

    result = CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\nhttp://localhost:11434\nqwen3:32b\n\n24\n\n",
    )
    assert result.exit_code == 0, result.output
    assert "default to the fast tier" not in result.output


def test_config_openai_provider_writes_provider_and_key(patched_paths, monkeypatch):
    cfg_path, _ = patched_paths
    seen: dict = {}

    def fake_list(provider, host, api_key=None):
        seen.update(provider=provider, host=host, api_key=api_key)
        return ["Qwen3-32B-4bit", "Qwen3-8B-4bit"]

    monkeypatch.setattr("decant.cli._list_models", fake_list)

    # Prompts: email, provider, host (accept openai default), API key, model,
    # fast model, cache TTL, brave key.
    result = CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\nopenai\n\nsk-local\nQwen3-32B-4bit\nQwen3-8B-4bit\n24\n\n",
    )
    assert result.exit_code == 0, result.output
    text = cfg_path.read_text()
    assert "provider: openai" in text
    assert "host: http://localhost:8000/v1" in text
    assert "api_key: sk-local" in text
    assert "model: Qwen3-32B-4bit" in text
    assert seen == {
        "provider": "openai",
        "host": "http://localhost:8000/v1",
        "api_key": "sk-local",
    }


def test_config_ollama_provider_skips_api_key_prompt(patched_paths, monkeypatch):
    cfg_path, _ = patched_paths
    monkeypatch.setattr("decant.cli._list_ollama_models", lambda host: ["qwen3:32b"])

    result = CliRunner().invoke(
        main,
        ["config"],
        input="alice@example.com\n\n\n\n\n24\n\n",
    )
    assert result.exit_code == 0, result.output
    assert "leave blank if your server has none" not in result.output
    text = cfg_path.read_text()
    assert "provider: ollama" in text
    assert "api_key: null" in text


def test_config_switching_provider_resets_host_default(patched_paths, monkeypatch):
    cfg_path, _ = patched_paths
    monkeypatch.setattr("decant.cli._list_models", lambda *a, **k: ["m"])

    CliRunner().invoke(
        main, ["config"], input="alice@example.com\n\n\n\n\n24\n\n"
    )
    assert "host: http://localhost:11434" in cfg_path.read_text()

    # Re-run, switch to openai, accept every default.
    result = CliRunner().invoke(main, ["config"], input="\nopenai\n\n\n\n\n\n\n")
    assert result.exit_code == 0, result.output
    assert "host: http://localhost:8000/v1" in cfg_path.read_text()


def test_list_models_openai_reads_v1_models(monkeypatch):
    import httpx

    from decant.cli import _list_models

    captured: dict = {}

    def fake_get(url, headers=None, timeout=None):
        captured.update(url=url, headers=headers)
        return httpx.Response(
            200,
            json={"object": "list", "data": [{"id": "a"}, {"id": "b"}]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("decant.cli.httpx.get", fake_get)
    assert _list_models("openai", "http://localhost:8000", "k") == ["a", "b"]
    assert captured["url"] == "http://localhost:8000/v1/models"
    assert captured["headers"] == {"Authorization": "Bearer k"}
