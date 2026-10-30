# Proposal

## Why

El TP quedó cerrado con IA 100 % local (Ollama). Se abre un escenario **productivo real** sin modelo
local disponible: el asistente debe correr en la nube. La opción elegida es **Groq** con
`openai/gpt-oss-120b` (free tier).

Migrar el chat a la nube sin más **exfiltraría datos personales de clientes** a un proveedor en
EE. UU.: hoy `listar_clientes` devuelve el documento completo (`name`, `phone`, `email`, `instagram`,
`address`, `notes`) y `notes` viaja además en ventas y reportes. Eso choca con la Ley 25.326
(transferencia internacional, finalidad) y con la promesa de privacidad del proyecto.

Este cambio habilita el modo cloud **sin enviar PII de clientes al modelo** y mantiene la
posibilidad de volver a Ollama para pruebas locales.

## What Changes

- **Proveedor de LLM configurable**: `LLM_PROVIDER=ollama|groq`; `rag.get_llm()` devuelve
  `ChatOllama` o `ChatOpenAI` (`openai/gpt-oss-120b`) según la variable. Embeddings y Chroma siguen
  locales. Ver ADR 0009.
- **Se eliminan del MCP** las tools `listar_clientes` y `crear_cliente`. El alta de clientes pasa a
  la UI del módulo de clientes. Ver ADR 0008.
- **El cliente se identifica sólo por nombre**: `crear_venta` recibe el nombre en `cliente_id` y el
  backend lo resuelve; si es ambiguo, se pide el nombre completo. El modelo nunca pide ni recibe ids.
- **Se omite `notes`** en `listar_ventas`, `crear_venta` y `resumen_negocio`: son notas internas que
  no aportan a la operatoria del chat.
- **Filtro de entrada `redact_pii`**: enmascara teléfonos, emails, CUIT/CUIL/DNI, Instagram y
  domicilios antes de llamar al modelo. El nombre **no** se enmascara.
- **Historial redactado**: se persiste y se reenvía el mismo texto enmascarado que vio el modelo.
- **Health check y env del MCP** pasan a depender del proveedor activo; `OPENAI_*` se propaga al
  subproceso MCP sólo en modo `groq`.
- **BREAKING (chat):** el asistente deja de poder listar clientes y darlos de alta; tampoco devuelve
  notas internas. La API HTTP (`/clients`, `/sales`) no cambia: la UI sigue operando igual.

Fuera de alcance: cambios en `docs/CASOS_DE_USO.md` (entregable validado); cambios de contrato de la
API HTTP; cambios en el frontend; seudonimización total del nombre; ruteo híbrido por tipo de
consulta; migración de embeddings a la nube.

## Capabilities

### New Capabilities

<!-- ninguna -->

### Modified Capabilities

- `ai-chat-assistant`:
  - Se reemplaza el requisito "El asistente usa un modelo local y no servicios cloud" por uno de
    **proveedor configurable** con la garantía de no enviar PII.
  - Se modifican los requisitos de disponibilidad (proveedor-agnósticos).
  - Se modifica el catálogo de tools MCP (sin `listar_clientes` ni `crear_cliente`; cliente por
    nombre; sin `notes`).
  - Se agregan requisitos de **minimización de datos personales** y de **redacción de entrada y
    historial**.

## Impact

- **Backend:** `app/config.py`, `app/services/llm/rag.py`, `app/services/llm/agent.py`,
  `app/services/llm/guardrails.py`, `app/services/llm/assistant.py`, `app/mcp_server.py`,
  `app/services/reports.py`, `app/main.py`, `requirements.txt`, `.env.example`.
- **Tests:** `tests/test_mcp_server.py`, `tests/test_assistant.py`, `tests/test_guardrails.py`,
  `tests/test_rag*`, y los que referencien `crear_cliente` o `notes` en el chat.
- **Frontend:** sin cambios (el chat consume `POST /chat` y `POST /chat/stream` igual).
- **Docs:** ADR 0007/0008/0009, `docs/SEGURIDAD.md`, `docs/MCP.md`, `docs/ARQUITECTURA.md`,
  `AGENTS.md` (§3.3/§3.4) y `docs/AI-ENGINEERING.md`. `docs/CASOS_DE_USO.md` **no se toca**.
