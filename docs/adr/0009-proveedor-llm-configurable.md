# 9. Proveedor de LLM configurable (Ollama local / Groq cloud)

**Estado:** Aceptada
**Fecha:** 20261030
**Contexto:** El proyecto necesita dos modos de ejecución que no pueden convivir en la misma rama
sin tocar código: **pruebas locales con Ollama** (rama `main`, sin cambios) y **producción en la
nube con Groq** (rama `cloud/main`). Si se reemplaza `ChatOllama` por `ChatOpenAI` de forma directa,
volver a local exige editar código y reinstalar dependencias; y la rama de pruebas quedaría
inservible.

## Alternativas consideradas

1. **Reemplazo total por `ChatOpenAI`** — simple, pero elimina la capacidad de correr local y
   contradice la necesidad de seguir probando con Ollama.
2. **Dos ramas con código divergente** — duplica mantenimiento y garantiza que se desincronicen.
3. **Un único código con proveedor seleccionable por variable de entorno** (elegida).

## Decisión

`rag.get_llm()` es la **única fábrica** del modelo de chat y devuelve una instancia según
`LLM_PROVIDER`:

- `LLM_PROVIDER=ollama` (default) → `ChatOllama` (comportamiento actual de `main`).
- `LLM_PROVIDER=groq` → `ChatOpenAI` con `model="openai/gpt-oss-120b"`,
  `base_url="https://api.groq.com/openai/v1"` y `api_key` desde el entorno.

Configuración nueva en `config.py`: `llm_provider`, `openai_api_key`, `openai_base_url`,
`openai_model`. Se **conservan** los settings `ollama_*`.

Reglas asociadas:

- El subproceso MCP recibe `OPENAI_*` **sólo si** `LLM_PROVIDER=groq` (no se propaga la key en modo
  local). `_server_env()` se encarga de condicionarlo.
- El health check reporta el proveedor activo (`services.llm`).
- Los **embeddings y Chroma siguen locales** en ambos modos: sólo cambia el modelo de chat.

## Consecuencias

**A favor:** una sola base de código; `main` sigue corriendo local sin cambios; cambiar de proveedor
es una variable de entorno; los tests pueden fijar el proveedor.

**En contra:** dos dependencias de proveedor (`langchain-ollama` y `langchain-openai`); el
comportamiento del tool-calling difiere entre modelos y hay que verificarlo por proveedor; la rama
`cloud/main` documenta el modo cloud, pero el código soporta ambos.

**Compatibilidad de dependencias.** Agregar `langchain-openai` a un stack anclado en
`langchain-core` 0.3 hace que pip resuelva `langchain-mcp-adapters` 0.2+, que requiere
`langchain-core` 1.x y rompe el import de `langchain_mcp_adapters`. Por eso las dos se anclan a la
línea probada: `langchain-openai>=0.2,<0.4` y `langchain-mcp-adapters>=0.1.10,<0.2`. Subir a
`langchain` 1.x es una migración aparte, no parte de este cambio.

**Impacto en el código:** `config.py`, `services/llm/rag.py` (`get_llm`),
`services/llm/agent.py` (`_server_env`), `main.py` (health), `requirements.txt`, `.env.example`,
`.env` de cada entorno.
