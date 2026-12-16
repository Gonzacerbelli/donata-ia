import pytest
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from app.config import settings
from app.services.llm import agent, rag


@pytest.fixture
def provider(monkeypatch):
    def select(name: str) -> None:
        monkeypatch.setattr(settings, "llm_provider", name)

    return select


def test_get_llm_devuelve_chatollama_en_modo_local(provider):
    provider("ollama")
    llm = rag.get_llm()
    assert isinstance(llm, ChatOllama)
    assert llm.model == settings.ollama_model


def test_get_llm_devuelve_chatopenai_en_modo_groq(provider, monkeypatch):
    provider("groq")
    monkeypatch.setattr(settings, "openai_api_key", "clave-de-prueba")
    llm = rag.get_llm()
    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name == settings.openai_model
    assert llm.openai_api_base == settings.openai_base_url


def test_get_llm_respeta_la_temperatura_explicita(provider, monkeypatch):
    provider("groq")
    monkeypatch.setattr(settings, "openai_api_key", "clave-de-prueba")
    llm = rag.get_llm(temperature=0)
    assert llm.temperature == 0


def test_server_env_local_no_propaga_configuracion_cloud(provider, monkeypatch):
    provider("ollama")
    monkeypatch.setenv("OPENAI_API_KEY", "no-debe-salir")
    env = agent._server_env()
    assert env["LLM_PROVIDER"] == "ollama"
    assert "OPENAI_API_KEY" not in env
    assert "OPENAI_BASE_URL" not in env
    assert "OPENAI_MODEL" not in env


def test_server_env_groq_propaga_configuracion_cloud(provider, monkeypatch):
    provider("groq")
    monkeypatch.setattr(settings, "openai_api_key", "clave-de-prueba")
    env = agent._server_env()
    assert env["LLM_PROVIDER"] == "groq"
    assert env["OPENAI_API_KEY"] == "clave-de-prueba"
    assert env["OPENAI_BASE_URL"] == settings.openai_base_url
    assert env["OPENAI_MODEL"] == settings.openai_model


async def test_health_reporta_llm_caido(client, monkeypatch):
    import app.main as main_module

    async def fake_check() -> bool:
        return False

    monkeypatch.setattr(main_module, "_check_llm", fake_check)
    response = await client.get("/health")
    body = response.json()
    assert body["status"] == "degraded"
    assert body["services"]["llm"] is False


async def test_health_reporta_llm_disponible(client, monkeypatch):
    import app.main as main_module

    async def fake_check() -> bool:
        return True

    monkeypatch.setattr(main_module, "_check_llm", fake_check)
    response = await client.get("/health")
    body = response.json()
    assert body["status"] == "ok"
    assert body["services"]["llm"] is True
