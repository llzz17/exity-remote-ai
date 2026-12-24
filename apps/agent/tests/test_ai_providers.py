"""Тесты AI-провайдеров: конфиг (миграция/CRUD/валидация), рантайм, локальная панель."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

import exity_agent.runtime as runtime_module
from exity_agent.config import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    MAX_AI_PROVIDERS,
    LOCAL_NO_KEY_PLACEHOLDER,
    load_config,
    normalize_ai_base_url,
    protect_api_key,
    validate_ai_api_key,
    validate_ai_model,
    validate_ai_name,
)
from exity_agent.errors import ActionError
from exity_agent.local_ui import LocalPanelServer
from exity_agent.runtime import AgentRuntime, probe_ai_models

from test_runtime import make_runtime


@pytest.fixture()
def clean_env(monkeypatch):
    for name in (
        "EXITY_AGENT_DATA_DIR", "EXITY_RELAY_WS_URL", "EXITY_RELAY_HTTP_URL", "EXITY_PUBLIC_RELAY_URL",
        "EXITY_LOCAL_UI_PORT", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


def _panel_parts(url: str) -> tuple[str, str]:
    from urllib.parse import parse_qs, urlparse
    parsed = urlparse(url)
    token = parse_qs(parsed.query)["token"][0]
    return f"http://127.0.0.1:{parsed.port}", token


def _mock_http(monkeypatch, handler):
    """Подменяет фабрику HTTP-клиента probe_ai_models на httpx.MockTransport."""
    def factory(timeout):
        return httpx.AsyncClient(timeout=timeout, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(runtime_module, "_new_async_http_client", factory)


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

def test_config_default_provider_and_legacy_properties(tmp_path, clean_env):
    cfg = load_config(tmp_path / "data")
    assert cfg.ai_active_provider_id == "deepseek"
    assert len(cfg.ai_providers) == 1
    provider = cfg.ai_providers[0]
    assert provider["id"] == "deepseek" and provider["name"] == "DeepSeek"
    assert provider["base_url"] == DEFAULT_DEEPSEEK_BASE_URL
    assert provider["model"] == DEFAULT_DEEPSEEK_MODEL
    assert provider["api_key_dpapi"] is None

    # Свойства обратной совместимости отражают активного провайдера.
    assert cfg.deepseek_base_url == DEFAULT_DEEPSEEK_BASE_URL
    assert cfg.deepseek_model == DEFAULT_DEEPSEEK_MODEL
    assert cfg.deepseek_api_key_dpapi is None
    assert cfg.api_key() == ""
    assert cfg.api_configured() is False

    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    assert "ai_providers" in raw and raw["ai_active_provider_id"] == "deepseek"
    assert "deepseek_api_key_dpapi" in raw and "deepseek_model" in raw and "deepseek_base_url" in raw

    cfg.set_api_key("sk-default-secret-1")
    assert cfg.api_configured() is True and cfg.api_key() == "sk-default-secret-1"
    cfg.save()
    text = cfg.config_path.read_text(encoding="utf-8")
    assert "sk-default-secret-1" not in text
    reloaded = load_config(tmp_path / "data")
    assert reloaded.api_key() == "sk-default-secret-1"
    assert reloaded.ai_providers[0]["api_key_dpapi"]
    assert reloaded.deepseek_api_key_dpapi == cfg.deepseek_api_key_dpapi


def test_config_migrates_legacy_deepseek_fields(tmp_path, clean_env):
    data = tmp_path / "data"
    cfg = load_config(data)
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    # Имитируем старый config.json: только deepseek_* поля, без ai_providers.
    raw.pop("ai_providers", None)
    raw.pop("ai_active_provider_id", None)
    raw["deepseek_api_key_dpapi"] = protect_api_key("sk-legacy-key-123456")
    raw["deepseek_base_url"] = "http://192.168.1.7:8000/v1"
    raw["deepseek_model"] = "legacy-model"
    cfg.config_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    migrated = load_config(data)
    assert len(migrated.ai_providers) == 1
    provider = migrated.ai_providers[0]
    assert provider["id"] == "deepseek" and provider["name"] == "DeepSeek"
    assert provider["base_url"] == "http://192.168.1.7:8000/v1"
    assert provider["model"] == "legacy-model"
    assert migrated.ai_active_provider_id == "deepseek"
    assert migrated.api_key() == "sk-legacy-key-123456"
    assert migrated.api_configured() is True
    assert migrated.deepseek_base_url == "http://192.168.1.7:8000/v1"
    assert migrated.deepseek_model == "legacy-model"
    # Миграция сохраняется в файл, ключ остаётся зашифрованным.
    saved_text = migrated.config_path.read_text(encoding="utf-8")
    assert "sk-legacy-key-123456" not in saved_text
    saved = json.loads(saved_text)
    assert saved["ai_providers"][0]["id"] == "deepseek"
    assert saved["ai_active_provider_id"] == "deepseek"

    # Старый конфиг без ключа: DeepSeek без ключа не считается настроенным.
    raw["deepseek_api_key_dpapi"] = None
    raw["deepseek_base_url"] = DEFAULT_DEEPSEEK_BASE_URL
    cfg.config_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    migrated_no_key = load_config(data)
    assert migrated_no_key.api_key() == ""
    assert migrated_no_key.api_configured() is False
    # А локальный/приватный legacy-адрес без ключа считается настроенным.
    raw["deepseek_base_url"] = "http://192.168.1.7:8000/v1"
    cfg.config_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    migrated_local = load_config(data)
    assert migrated_local.api_key() == ""
    assert migrated_local.api_configured() is True


def test_config_provider_crud_persist_and_no_key_loss(tmp_path, clean_env):
    cfg = load_config(tmp_path / "data")
    openai = cfg.add_provider(
        name="OpenAI", base_url="https://api.openai.com/v1/", model="gpt-4o-mini",
        api_key="sk-openai-secret", activate=True,
    )
    assert openai["id"] != "deepseek" and cfg.ai_active_provider_id == openai["id"]
    assert cfg.api_key() == "sk-openai-secret"
    assert cfg.deepseek_model == "gpt-4o-mini"
    assert cfg.deepseek_base_url == "https://api.openai.com/v1"

    ollama = cfg.add_provider(
        name="", base_url=" 192.168.1.10:11434/v1/ ", model="llama3.1",
    )
    assert ollama["name"] == "192.168.1.10"  # имя по умолчанию — host
    assert ollama["base_url"] == "http://192.168.1.10:11434/v1"
    assert ollama["api_key_dpapi"] is None
    assert cfg.ai_active_provider_id == openai["id"]  # без activate активный не сменился

    public = cfg.public_providers()
    dumped = json.dumps(public, ensure_ascii=False)
    assert "sk-openai-secret" not in dumped and "dpapi" not in dumped
    by_id = {p["id"]: p for p in public}
    assert by_id["deepseek"]["configured"] is False and by_id["deepseek"]["hasKey"] is False
    assert by_id[openai["id"]]["configured"] is True and by_id[openai["id"]]["hasKey"] is True
    assert by_id[openai["id"]]["active"] is True
    assert by_id[ollama["id"]]["configured"] is True and by_id[ollama["id"]]["hasKey"] is False
    assert by_id[ollama["id"]]["local"] is True

    # Переключение активного на локального без ключа.
    cfg.set_active_provider(ollama["id"])
    assert cfg.ai_active_provider_id == ollama["id"]
    assert cfg.api_key() == ""
    assert cfg.api_configured() is True  # локальный/приватный хост без ключа
    assert cfg.deepseek_model == "llama3.1"
    assert cfg.deepseek_base_url == "http://192.168.1.10:11434/v1"

    # Обновление: пустой apiKey не затирает сохранённый, clearApiKey очищает.
    cfg.update_provider(openai["id"], model="gpt-4o", api_key="")
    assert cfg.get_provider(openai["id"])["model"] == "gpt-4o"
    assert cfg.provider_api_key(cfg.get_provider(openai["id"])) == "sk-openai-secret"
    cfg.update_provider(ollama["id"], name="Ollama LAN", base_url="http://192.168.1.10:11434/v1")
    assert cfg.get_provider(ollama["id"])["name"] == "Ollama LAN"

    cfg.save()
    text = cfg.config_path.read_text(encoding="utf-8")
    assert "sk-openai-secret" not in text
    reloaded = load_config(tmp_path / "data")
    assert len(reloaded.ai_providers) == 3
    assert reloaded.ai_active_provider_id == ollama["id"]
    assert reloaded.provider_api_key(reloaded.get_provider(openai["id"])) == "sk-openai-secret"
    assert reloaded.get_provider(ollama["id"])["name"] == "Ollama LAN"
    assert reloaded.get_provider(openai["id"])["model"] == "gpt-4o"

    reloaded.update_provider(openai["id"], clear_api_key=True)
    assert reloaded.provider_has_key(reloaded.get_provider(openai["id"])) is False
    with pytest.raises(ValueError):
        reloaded.update_provider(openai["id"], api_key="sk-new", clear_api_key=True)

    # Удаление активного переключает активного на оставшегося.
    reloaded.set_active_provider(ollama["id"])
    reloaded.delete_provider(ollama["id"])
    assert reloaded.get_provider(ollama["id"]) is None
    assert reloaded.ai_active_provider_id == reloaded.ai_providers[0]["id"]
    with pytest.raises(ValueError):
        reloaded.delete_provider("missing-id")


def test_config_validation_and_limits(tmp_path, clean_env):
    assert normalize_ai_base_url("192.168.1.5:11434/v1") == "http://192.168.1.5:11434/v1"
    assert normalize_ai_base_url(" localhost:11434/v1/ ") == "http://localhost:11434/v1"
    assert normalize_ai_base_url("https://api.deepseek.com/") == "https://api.deepseek.com"
    assert normalize_ai_base_url("https://api.openai.com/v1/") == "https://api.openai.com/v1"
    assert normalize_ai_base_url("HTTP://127.0.0.1:8080/api/v1/") == "http://127.0.0.1:8080/api/v1"
    assert normalize_ai_base_url("[::1]:11434/v1") == "http://[::1]:11434/v1"

    for bad in (
        "", "   ", "http://", "ftp://example.com/v1", "http://bad host/v1",
        "http://host/v1?x=1", "http://host/v1#frag", "http://user:pass@host/v1",
        "http://host:99999/v1", "http://host:abc/v1", "http://host/\x01v1", "http://host/\tv1",
        "https://" + "a" * 600, 123, None,
    ):
        with pytest.raises(ValueError):
            normalize_ai_base_url(bad)

    with pytest.raises(ValueError):
        validate_ai_model("")
    with pytest.raises(ValueError):
        validate_ai_model("bad model")
    with pytest.raises(ValueError):
        validate_ai_model("m" * 121)
    assert validate_ai_model(" gpt-4o-mini ") == "gpt-4o-mini"
    with pytest.raises(ValueError):
        validate_ai_api_key("bad key")
    with pytest.raises(ValueError):
        validate_ai_api_key("k" * 401)
    assert validate_ai_api_key("") is None and validate_ai_api_key(None) is None
    assert validate_ai_api_key(" sk-abc ") == "sk-abc"
    with pytest.raises(ValueError):
        validate_ai_name("n" * 61, base_url="http://localhost:1/v1", model="m")
    assert validate_ai_name(None, base_url="http://192.168.1.5:11434/v1", model="m") == "192.168.1.5"
    assert validate_ai_name("", base_url="http://localhost:1/v1", model="my-model") == "localhost"

    cfg = load_config(tmp_path / "data")
    # Валидация в add_provider
    for kwargs in (
        {"base_url": "bad url", "model": "m"},
        {"base_url": "http://localhost:1/v1", "model": "bad model"},
        {"base_url": "http://localhost:1/v1", "model": "m", "name": "n" * 61},
        {"base_url": "http://localhost:1/v1", "model": "m", "api_key": "bad key"},
    ):
        with pytest.raises(ValueError):
            cfg.add_provider(**kwargs)
    # Лимит провайдеров
    while len(cfg.ai_providers) < MAX_AI_PROVIDERS:
        cfg.add_provider(name=f"P{len(cfg.ai_providers)}", base_url=f"http://localhost:{9000 + len(cfg.ai_providers)}/v1", model="m")
    assert len(cfg.ai_providers) == MAX_AI_PROVIDERS
    with pytest.raises(ValueError):
        cfg.add_provider(base_url="http://localhost:9999/v1", model="m")
    # Нельзя удалить единственного
    single = load_config(tmp_path / "single")
    with pytest.raises(ValueError):
        single.delete_provider("deepseek")
    with pytest.raises(ValueError):
        single.set_active_provider("nope")
    with pytest.raises(ValueError):
        single.update_provider("nope", model="x")


def test_config_configured_rules_and_env_overrides(tmp_path, clean_env, monkeypatch):
    cfg = load_config(tmp_path / "data")
    # DeepSeek без ключа (публичный хост) — не настроен.
    assert cfg.api_configured() is False
    # Публичный не-DeepSeek без ключа — не настроен; локальный — настроен.
    public_p = cfg.add_provider(name="OpenAI", base_url="https://api.openai.com/v1", model="gpt-4o-mini")
    cfg.set_active_provider(public_p["id"])
    assert cfg.api_configured() is False
    assert cfg.provider_configured({"base_url": "http://localhost:11434/v1", "model": "llama3.1", "api_key_dpapi": None}) is True
    assert cfg.provider_configured({"base_url": "http://10.0.0.5:8000/v1", "model": "m", "api_key_dpapi": None}) is True
    assert cfg.provider_configured({"base_url": "http://172.16.5.2:8000/v1", "model": "m", "api_key_dpapi": None}) is True
    assert cfg.provider_configured({"base_url": "https://api.groq.com/openai/v1", "model": "m", "api_key_dpapi": None}) is False
    assert cfg.provider_configured({}) is False

    # DEEPSEEK_API_KEY (env) действует только на встроенный DeepSeek.
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-only")
    assert cfg.api_key() == "" and cfg.api_configured() is False
    cfg.set_active_provider("deepseek")
    assert cfg.api_key() == "sk-env-only" and cfg.api_configured() is True
    # DEEPSEEK_MODEL/BASE_URL применяются лениво и не сохраняются.
    monkeypatch.setenv("DEEPSEEK_MODEL", "env-model")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://env-host:9999/v1/")
    assert cfg.deepseek_model == "env-model"
    assert cfg.deepseek_base_url == "http://env-host:9999/v1"
    cfg.save()
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    assert "sk-env-only" not in cfg.config_path.read_text(encoding="utf-8")
    deepseek_saved = next(p for p in raw["ai_providers"] if p["id"] == "deepseek")
    assert deepseek_saved["model"] == DEFAULT_DEEPSEEK_MODEL
    assert deepseek_saved["base_url"] == DEFAULT_DEEPSEEK_BASE_URL
    assert deepseek_saved["api_key_dpapi"] is None
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL"):
        monkeypatch.delenv(name)
    reloaded = load_config(tmp_path / "data")
    assert reloaded.deepseek_model == DEFAULT_DEEPSEEK_MODEL
    assert reloaded.deepseek_base_url == DEFAULT_DEEPSEEK_BASE_URL
    assert reloaded.api_key() == ""


def test_config_load_sanitizes_provider_entries(tmp_path, clean_env):
    data = tmp_path / "data"
    cfg = load_config(data)
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    raw["ai_providers"] = [
        {"id": "bad", "name": "Bad", "base_url": "not a url", "model": "m", "api_key_dpapi": None},
        "not-a-dict",
        {"id": "dup", "name": "First", "base_url": "http://localhost:1/v1/", "model": "m1", "api_key_dpapi": "x"},
        {"id": "dup", "name": "", "base_url": "http://localhost:2/v1", "model": "m2", "api_key_dpapi": None},
        {"name": "NoId", "base_url": "http://localhost:3/v1", "model": "m3"},
    ]
    raw["ai_active_provider_id"] = "gone"
    cfg.config_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    loaded = load_config(data)
    ids = [p["id"] for p in loaded.ai_providers]
    assert len(ids) == 3 and len(set(ids)) == 3
    assert "bad" not in ids and "dup" in ids and "gone" not in ids
    assert loaded.ai_active_provider_id in ids
    first = loaded.get_provider("dup")
    assert first["base_url"] == "http://localhost:1/v1"
    assert first["api_key_dpapi"] == "x"
    saved = json.loads(loaded.config_path.read_text(encoding="utf-8"))
    assert len(saved["ai_providers"]) == 3
    assert saved["ai_active_provider_id"] == loaded.ai_active_provider_id

    # Пустой список ai_providers → миграция/дефолтный DeepSeek.
    raw["ai_providers"] = []
    raw["ai_active_provider_id"] = ""
    raw["deepseek_api_key_dpapi"] = protect_api_key("sk-empty-list-key")
    cfg.config_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    loaded_empty = load_config(data)
    assert [p["id"] for p in loaded_empty.ai_providers] == ["deepseek"]
    assert loaded_empty.api_key() == "sk-empty-list-key"
    assert loaded_empty.ai_active_provider_id == "deepseek"


# ---------------------------------------------------------------------------
# Рантайм
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_runtime_ai_settings_state_hello_status_provider(tmp_path, monkeypatch, clean_env):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        settings = runtime._ai_settings()
        assert settings["api_key"] == ""
        assert settings["base_url"] == DEFAULT_DEEPSEEK_BASE_URL
        assert settings["model"] == DEFAULT_DEEPSEEK_MODEL
        assert settings["provider_id"] == "deepseek" and settings["provider_name"] == "DeepSeek"
        assert runtime.config.api_configured() is False

        # Добавляем OpenRouter с ключом и делаем активным.
        result = await runtime.add_ai_provider({
            "name": "OpenRouter", "baseUrl": "https://openrouter.ai/api/v1/", "model": "openai/gpt-4o-mini",
            "apiKey": "sk-or-secret-abcdef", "activate": True,
        })
        assert result["ok"] is True
        assert result["provider"]["active"] is True and result["provider"]["hasKey"] is True
        openrouter_id = result["provider"]["id"]
        assert "sk-or-secret-abcdef" not in json.dumps(result, ensure_ascii=False)

        settings = runtime._ai_settings()
        assert settings["api_key"] == "sk-or-secret-abcdef"
        assert settings["base_url"] == "https://openrouter.ai/api/v1"
        assert settings["model"] == "openai/gpt-4o-mini"
        assert settings["provider_name"] == "OpenRouter" and settings["provider_id"] == openrouter_id

        state = await runtime.local_state()
        ai = state["ai"]
        assert ai["configured"] is True
        assert ai["model"] == "openai/gpt-4o-mini"
        assert ai["provider"] == "OpenRouter" and ai["providerId"] == openrouter_id
        assert len(ai["providers"]) == 2
        state_dump = json.dumps(state, ensure_ascii=False)
        assert "sk-or-secret-abcdef" not in state_dump
        assert "api_key_dpapi" not in state_dump and "apiKey" not in state_dump

        status_ai = runtime._build_status()["ai"]
        assert status_ai["provider"] == "OpenRouter" and status_ai["providerId"] == openrouter_id
        assert status_ai["configured"] is True and status_ai["model"] == "openai/gpt-4o-mini"
        assert "sk-or-secret-abcdef" not in json.dumps(status_ai, ensure_ascii=False)
        hello_ai = runtime._build_hello()["ai"]
        assert hello_ai["provider"] == "OpenRouter" and hello_ai["providerId"] == openrouter_id
        assert hello_ai["configured"] is True and hello_ai["model"] == "openai/gpt-4o-mini"
        assert "sk-or-secret-abcdef" not in json.dumps(hello_ai, ensure_ascii=False)

        # Локальный сервер без ключа: configured=True, оркестратор получает заглушку ключа.
        local_result = await runtime.add_ai_provider({
            "baseUrl": "192.168.1.10:11434/v1", "model": "llama3.1", "activate": True,
        })
        local_id = local_result["provider"]["id"]
        assert local_result["provider"]["name"] == "192.168.1.10"
        assert local_result["provider"]["baseUrl"] == "http://192.168.1.10:11434/v1"
        assert local_result["provider"]["hasKey"] is False and local_result["provider"]["configured"] is True
        settings = runtime._ai_settings()
        assert settings["api_key"] == LOCAL_NO_KEY_PLACEHOLDER
        assert settings["base_url"] == "http://192.168.1.10:11434/v1"
        assert settings["model"] == "llama3.1"
        state = await runtime.local_state()
        assert state["ai"]["configured"] is True and state["ai"]["provider"] == "192.168.1.10"

        # Переключение обратно на DeepSeek без ключа.
        act = await runtime.activate_ai_provider({"id": "deepseek"})
        assert act["ok"] is True and act["provider"]["active"] is True
        assert runtime.config.api_configured() is False
        assert runtime._ai_settings()["api_key"] == ""

        # Обновление: пустой apiKey не меняет ключ; clearApiKey очищает.
        upd = await runtime.update_ai_provider({"id": openrouter_id, "model": "openai/gpt-4o", "apiKey": ""})
        assert upd["provider"]["model"] == "openai/gpt-4o" and upd["provider"]["hasKey"] is True
        assert runtime.config.provider_api_key(runtime.config.get_provider(openrouter_id)) == "sk-or-secret-abcdef"
        upd = await runtime.update_ai_provider({"id": openrouter_id, "apiKey": "sk-or-new-key"})
        assert runtime.config.provider_api_key(runtime.config.get_provider(openrouter_id)) == "sk-or-new-key"
        upd = await runtime.update_ai_provider({"id": openrouter_id, "clearApiKey": True})
        assert upd["provider"]["hasKey"] is False and upd["provider"]["configured"] is False

        # Удаление активного и запрет удаления единственного.
        await runtime.activate_ai_provider({"id": local_id})
        deleted = await runtime.delete_ai_provider({"id": local_id})
        assert deleted["ok"] is True and deleted["activeProviderId"] == "deepseek"
        await runtime.delete_ai_provider({"id": openrouter_id})
        with pytest.raises(ActionError):
            await runtime.delete_ai_provider({"id": "deepseek"})
        with pytest.raises(ActionError):
            await runtime.activate_ai_provider({"id": "missing"})
        with pytest.raises(ActionError):
            await runtime.add_ai_provider({"baseUrl": "bad url", "model": "m"})
        with pytest.raises(ActionError):
            await runtime.update_ai_provider({"id": openrouter_id, "baseUrl": "ftp://bad"})

        audit_text = runtime.config.audit_path.read_text(encoding="utf-8")
        for secret in ("sk-or-secret-abcdef", "sk-or-new-key"):
            assert secret not in audit_text
        state_json = await runtime.local_state()
        assert "sk-or-secret-abcdef" not in json.dumps(state_json, ensure_ascii=False)
        assert "sk-or-new-key" not in json.dumps(state_json, ensure_ascii=False)
        kinds = [json.loads(line)["kind"] for line in audit_text.splitlines() if line.strip()]
        for expected in ("ai_provider_added", "ai_provider_updated", "ai_provider_deleted", "ai_provider_activated"):
            assert expected in kinds
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_runtime_legacy_update_settings_targets_active_provider(tmp_path, monkeypatch, clean_env):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        added = await runtime.add_ai_provider({
            "name": "OpenAI", "baseUrl": "https://api.openai.com/v1", "model": "gpt-4o-mini",
            "apiKey": "sk-openai-old", "activate": True,
        })
        openai_id = added["provider"]["id"]
        # Старые поля update_settings меняют активного провайдера (OpenAI), а не DeepSeek.
        result = await runtime.update_settings({
            "deepseekApiKey": "sk-openai-new", "deepseekModel": "gpt-4o",
        })
        assert result["ok"] is True
        assert result["ai"] == {"configured": True, "model": "gpt-4o"}
        assert result["apiKeyChanged"] is True
        assert runtime.config.provider_api_key(runtime.config.get_provider(openai_id)) == "sk-openai-new"
        deepseek = runtime.config.get_provider("deepseek")
        assert runtime.config.provider_api_key(deepseek) == ""
        assert deepseek["model"] == DEFAULT_DEEPSEEK_MODEL
        raw = json.loads(runtime.config.config_path.read_text(encoding="utf-8"))
        assert raw["ai_active_provider_id"] == openai_id
        assert raw["deepseek_model"] == "gpt-4o"
        state = await runtime.local_state()
        assert state["ai"]["provider"] == "OpenAI" and state["ai"]["model"] == "gpt-4o"
        # Пустой ключ не затирает; пробелы — ошибка.
        await runtime.update_settings({"deepseekApiKey": ""})
        assert runtime.config.api_key() == "sk-openai-new"
        with pytest.raises(ActionError):
            await runtime.update_settings({"deepseekApiKey": "bad key with spaces"})
        with pytest.raises(ActionError):
            await runtime.update_settings({"deepseekModel": "bad model"})
        with pytest.raises(ActionError):
            await runtime.update_settings({"workspaceDir": str(tmp_path / "no-such-dir")})
    finally:
        await runtime.stop()


# ---------------------------------------------------------------------------
# Проверка подключения (probe)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_probe_ai_models_success_auth_and_errors(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"object": "list", "data": [{"id": f"model-{i}"} for i in range(12)]})

    _mock_http(monkeypatch, handler)
    result = await probe_ai_models("http://192.168.1.10:11434/v1/", "")
    assert result["ok"] is True
    assert result["models"] == [f"model-{i}" for i in range(10)]
    assert len(seen) == 1
    assert str(seen[0].url) == "http://192.168.1.10:11434/v1/models"
    assert "authorization" not in {k.lower() for k in seen[0].headers.keys()}

    result = await probe_ai_models("https://api.deepseek.com", "sk-probe-secret")
    assert result["ok"] is True
    assert seen[-1].headers.get("authorization") == "Bearer sk-probe-secret"
    assert str(seen[-1].url) == "https://api.deepseek.com/models"

    def status_handler(status: int, body=None):
        def handler(request: httpx.Request) -> httpx.Response:
            if body is None:
                return httpx.Response(status, text="")
            return httpx.Response(status, json=body)
        return handler

    _mock_http(monkeypatch, status_handler(401, {"error": {"message": "bad key sk-probe-secret"}}))
    res = await probe_ai_models("https://api.openai.com/v1", "sk-probe-secret")
    assert res["ok"] is False and "401" in res["error"]
    assert "sk-probe-secret" not in res["error"]
    assert "error" in res
    assert set(res) == {"ok", "error"}

    _mock_http(monkeypatch, status_handler(404))
    res = await probe_ai_models("https://api.example.com/wrong")
    assert res["ok"] is False and "404" in res["error"] and "/v1" in res["error"]

    _mock_http(monkeypatch, status_handler(500))
    res = await probe_ai_models("https://api.example.com/v1", "sk-probe-secret")
    assert res["ok"] is False and "500" in res["error"] and "sk-probe-secret" not in res["error"]

    _mock_http(monkeypatch, lambda request: httpx.Response(200, text="<html>not json</html>"))
    res = await probe_ai_models("https://api.example.com/v1")
    assert res["ok"] is False and "JSON" in res["error"]

    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    _mock_http(monkeypatch, raise_timeout)
    res = await probe_ai_models("http://10.0.0.1:8000/v1")
    assert res["ok"] is False and "таймаут" in res["error"].lower()

    def raise_connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _mock_http(monkeypatch, raise_connect)
    res = await probe_ai_models("http://10.0.0.1:8000/v1", "sk-probe-secret")
    assert res["ok"] is False and "ConnectError" in res["error"] and "sk-probe-secret" not in res["error"]


@pytest.mark.asyncio
async def test_runtime_test_ai_provider_uses_stored_key_and_audits_safely(tmp_path, monkeypatch, clean_env):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}, {"id": "gpt-4o"}]})

    _mock_http(monkeypatch, handler)
    try:
        added = await runtime.add_ai_provider({
            "name": "OpenAI", "baseUrl": "https://api.openai.com/v1", "model": "gpt-4o-mini",
            "apiKey": "sk-stored-key-999",
        })
        provider_id = added["provider"]["id"]
        # Проверка без apiKey в теле использует сохранённый ключ, но не возвращает его.
        result = await runtime.test_ai_provider({"id": provider_id})
        assert result == {"ok": True, "models": ["gpt-4o-mini", "gpt-4o"]}
        assert str(requests[-1].url) == "https://api.openai.com/v1/models"
        assert requests[-1].headers.get("authorization") == "Bearer sk-stored-key-999"

        # Проверка нового (несохранённого) адреса с переданным ключом.
        result = await runtime.test_ai_provider({
            "baseUrl": "192.168.1.10:11434/v1", "apiKey": "",
        })
        assert result["ok"] is True
        assert str(requests[-1].url) == "http://192.168.1.10:11434/v1/models"
        assert "authorization" not in {k.lower() for k in requests[-1].headers.keys()}

        # Переданный apiKey имеет приоритет над сохранённым.
        await runtime.test_ai_provider({"id": provider_id, "apiKey": "sk-temp-key"})
        assert requests[-1].headers.get("authorization") == "Bearer sk-temp-key"

        for bad in ({}, {"baseUrl": ""}, {"id": "missing"}, {"baseUrl": "bad url"}, {"baseUrl": "http://localhost:1/v1", "apiKey": "bad key"}):
            with pytest.raises(ActionError):
                await runtime.test_ai_provider(bad)

        audit_text = runtime.config.audit_path.read_text(encoding="utf-8")
        assert "ai_provider_tested" in audit_text
        for secret in ("sk-stored-key-999", "sk-temp-key"):
            assert secret not in audit_text
        # Ошибка проверки тоже пишется в аудит и не содержит ключа.
        _mock_http(monkeypatch, lambda request: httpx.Response(401, json={"error": {"message": "invalid key sk-stored-key-999"}}))
        failed = await runtime.test_ai_provider({"id": provider_id})
        assert failed["ok"] is False and "sk-stored-key-999" not in failed["error"]
        audit_text = runtime.config.audit_path.read_text(encoding="utf-8")
        assert "sk-stored-key-999" not in audit_text
    finally:
        await runtime.stop()


# ---------------------------------------------------------------------------
# Локальная панель
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_local_panel_ai_providers_end_to_end(tmp_path, monkeypatch, clean_env):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    panel = LocalPanelServer(runtime, port=0)
    url = panel.start()
    base, token = _panel_parts(url)
    headers = {"X-Exity-Token": token}
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": [{"id": "openai/gpt-4o-mini"}, {"id": "openai/gpt-4o"}]})

    _mock_http(monkeypatch, handler)
    try:
        # Панель отвечает с Connection: close; без keep-alive исключаем гонку переиспользования сокета.
        limits = httpx.Limits(max_keepalive_connections=0, max_connections=10)
        async with httpx.AsyncClient(base_url=base, timeout=10.0, limits=limits) as client:
            # Разметка панели обновлена на AI-провайдеров.
            r = await client.get(f"/?token={token}")
            assert r.status_code == 200
            assert "AI-провайдеры (нейросети)" in r.text
            assert "Адрес API (IP или URL)" in r.text
            assert "OpenAI-совместимые" in r.text and "локальные нейросети" in r.text
            assert 'id="chip-ai"' in r.text and ">AI<" in r.text
            assert "API-ключ DeepSeek" not in r.text
            assert "style-src 'self' 'unsafe-inline'" in r.headers.get("Content-Security-Policy", "")
            js = (await client.get("/assets/panel.js")).text
            assert "/api/ai/providers" in js and "Сделать активным" in js and "Проверить" in js
            assert "DeepSeek" not in js or "ai-provider" in js

            # Авторизация обязательна.
            assert (await client.get("/api/ai/providers")).status_code == 401
            assert (await client.post("/api/ai/providers", json={})).status_code == 401
            assert (await client.post("/api/ai/providers/test", json={})).status_code == 401
            assert (await client.post("/api/ai/providers/activate", json={"id": "deepseek"})).status_code == 401
            assert (await client.post("/api/ai/providers/delete", json={"id": "deepseek"})).status_code == 401

            # Список по умолчанию: встроенный DeepSeek без секретов.
            r = await client.get("/api/ai/providers", headers=headers)
            assert r.status_code == 200
            data = r.json()
            assert data["ok"] is True and data["activeProviderId"] == "deepseek"
            assert len(data["providers"]) == 1
            assert data["providers"][0]["id"] == "deepseek"
            assert data["providers"][0]["active"] is True and data["providers"][0]["configured"] is False
            dump = json.dumps(data, ensure_ascii=False)
            assert "apiKey" not in dump and "dpapi" not in dump and "api_key" not in dump

            # Добавление провайдера с ключом и активацией.
            r = await client.post("/api/ai/providers", headers=headers, json={
                "name": "OpenRouter", "baseUrl": "openrouter.ai/api/v1/", "model": "openai/gpt-4o-mini",
                "apiKey": "sk-or-panel-secret", "activate": True,
            })
            assert r.status_code == 200
            data = r.json()
            assert data["ok"] is True and data["provider"]["active"] is True
            assert data["provider"]["baseUrl"] == "http://openrouter.ai/api/v1"
            assert data["provider"]["hasKey"] is True and data["provider"]["configured"] is True
            provider_id = data["provider"]["id"]
            assert "sk-or-panel-secret" not in json.dumps(data, ensure_ascii=False)

            # /api/state и /api/ai/providers не содержат ключей.
            r = await client.get("/api/state", headers=headers)
            assert r.status_code == 200
            state = r.json()
            assert state["ai"]["provider"] == "OpenRouter" and state["ai"]["providerId"] == provider_id
            assert state["ai"]["configured"] is True and state["ai"]["model"] == "openai/gpt-4o-mini"
            assert len(state["ai"]["providers"]) == 2
            assert "sk-or-panel-secret" not in json.dumps(state, ensure_ascii=False)
            assert "apiKey" not in json.dumps(state["ai"], ensure_ascii=False)

            # Обновление: пустой apiKey не меняет сохранённый ключ.
            r = await client.post("/api/ai/providers/update", headers=headers, json={
                "id": provider_id, "name": "OpenRouter.ai", "model": "openai/gpt-4o", "apiKey": "",
            })
            assert r.status_code == 200
            data = r.json()
            assert data["provider"]["name"] == "OpenRouter.ai" and data["provider"]["model"] == "openai/gpt-4o"
            assert data["provider"]["hasKey"] is True
            assert runtime.config.provider_api_key(runtime.config.get_provider(provider_id)) == "sk-or-panel-secret"
            assert "sk-or-panel-secret" not in json.dumps(data, ensure_ascii=False)

            # Проверка подключения через панель: используется сохранённый ключ.
            r = await client.post("/api/ai/providers/test", headers=headers, json={"id": provider_id})
            assert r.status_code == 200
            assert r.json() == {"ok": True, "models": ["openai/gpt-4o-mini", "openai/gpt-4o"]}
            assert str(requests[-1].url) == "http://openrouter.ai/api/v1/models"
            assert requests[-1].headers.get("authorization") == "Bearer sk-or-panel-secret"

            # Проверка нового адреса без сохранения.
            r = await client.post("/api/ai/providers/test", headers=headers, json={
                "baseUrl": "192.168.1.10:11434/v1", "apiKey": "",
            })
            assert r.status_code == 200 and r.json()["ok"] is True
            assert str(requests[-1].url) == "http://192.168.1.10:11434/v1/models"
            assert "authorization" not in {k.lower() for k in requests[-1].headers.keys()}

            # Ошибка проверки: 200 с ok=false и понятным текстом, ключ не утекает.
            def fail_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(401, json={"error": {"message": "invalid api key sk-or-panel-secret"}})
            _mock_http(monkeypatch, fail_handler)
            r = await client.post("/api/ai/providers/test", headers=headers, json={"id": provider_id})
            assert r.status_code == 200
            body = r.json()
            assert body["ok"] is False and "401" in body["error"]
            assert "sk-or-panel-secret" not in json.dumps(body, ensure_ascii=False)

            # Валидация: ошибки 400 без изменения состояния.
            assert (await client.post("/api/ai/providers", headers=headers, json={"baseUrl": "bad url", "model": "m"})).status_code == 400
            assert (await client.post("/api/ai/providers", headers=headers, json={"baseUrl": "http://localhost:1/v1", "model": ""})).status_code == 400
            assert (await client.post("/api/ai/providers", headers=headers, json={"baseUrl": "http://localhost:1/v1", "model": "m", "apiKey": "bad key"})).status_code == 400
            assert (await client.post("/api/ai/providers/update", headers=headers, json={"id": provider_id, "baseUrl": "ftp://x"})).status_code == 400
            assert (await client.post("/api/ai/providers/update", headers=headers, json={"id": "missing", "model": "m"})).status_code == 400
            assert (await client.post("/api/ai/providers/activate", headers=headers, json={"id": "missing"})).status_code == 400
            assert (await client.post("/api/ai/providers/test", headers=headers, json={"id": "missing"})).status_code == 400
            assert (await client.post("/api/ai/providers/test", headers=headers, json={})).status_code == 400
            assert (await client.post("/api/ai/providers/delete", headers=headers, json={"id": "missing"})).status_code == 400
            # Единственного провайдера удалить нельзя.
            r = await client.post("/api/ai/providers/activate", headers=headers, json={"id": "deepseek"})
            assert r.status_code == 200 and r.json()["provider"]["active"] is True
            r = await client.post("/api/ai/providers/delete", headers=headers, json={"id": provider_id})
            assert r.status_code == 200 and r.json()["deleted"] == provider_id
            r = await client.post("/api/ai/providers/delete", headers=headers, json={"id": "deepseek"})
            assert r.status_code == 400 and r.json()["ok"] is False and "единственного" in r.json()["error"]
            r = await client.get("/api/ai/providers", headers=headers)
            assert [p["id"] for p in r.json()["providers"]] == ["deepseek"]

            # Локальный сервер без ключа через панель.
            r = await client.post("/api/ai/providers", headers=headers, json={
                "name": "Ollama LAN", "baseUrl": "192.168.1.10:11434/v1", "model": "llama3.1", "apiKey": "", "activate": True,
            })
            assert r.status_code == 200
            data = r.json()
            assert data["provider"]["baseUrl"] == "http://192.168.1.10:11434/v1"
            assert data["provider"]["hasKey"] is False and data["provider"]["configured"] is True
            local_id = data["provider"]["id"]
            # clearApiKey очищает сохранённый ключ (публичный провайдер становится не настроен).
            r = await client.post("/api/ai/providers/activate", headers=headers, json={"id": "deepseek"})
            assert r.status_code == 200
            r = await client.post("/api/ai/providers", headers=headers, json={
                "name": "PublicNoKey", "baseUrl": "https://api.example.com/v1", "model": "m",
            })
            pub_id = r.json()["provider"]["id"]
            assert r.json()["provider"]["configured"] is False and r.json()["provider"]["active"] is False
            r = await client.post("/api/ai/providers/update", headers=headers, json={"id": pub_id, "apiKey": "sk-pub-temp"})
            assert r.json()["provider"]["hasKey"] is True and r.json()["provider"]["configured"] is True
            r = await client.post("/api/ai/providers/update", headers=headers, json={"id": pub_id, "clearApiKey": True})
            assert r.json()["provider"]["hasKey"] is False and r.json()["provider"]["configured"] is False

            # Аудит: без секретов, все действия отражены.
            r = await client.get("/api/audit?limit=100", headers=headers)
            assert r.status_code == 200
            entries = r.json()["entries"]
            kinds = [e["kind"] for e in entries]
            for expected in (
                "ai_provider_added", "ai_provider_updated", "ai_provider_tested",
                "ai_provider_activated", "ai_provider_deleted",
            ):
                assert expected in kinds
            audit_dump = json.dumps(entries, ensure_ascii=False)
            for secret in ("sk-or-panel-secret", "sk-pub-temp"):
                assert secret not in audit_dump
            # В файле конфигурации ключи только в зашифрованном виде.
            cfg_text = runtime.config.config_path.read_text(encoding="utf-8")
            assert "sk-or-panel-secret" not in cfg_text and "sk-pub-temp" not in cfg_text
            assert local_id in [p["id"] for p in json.loads(cfg_text)["ai_providers"]]
    finally:
        panel.stop()
        await runtime.stop()
