# Tasks

## 1. Configuración del proveedor de LLM

- [ ] 1.1 Agregar en `backend/app/config.py` los settings `llm_provider` (default `ollama`), `openai_api_key`, `openai_base_url` (default `https://api.groq.com/openai/v1`) y `openai_model` (default `openai/gpt-oss-120b`), conservando los `ollama_*`.
- [ ] 1.2 Convertir `backend/app/services/llm/rag.py:get_llm` en fábrica polimórfica (`ChatOllama` o `ChatOpenAI` según `llm_provider`), manteniendo la firma `get_llm(temperature=None)`.
- [ ] 1.3 Agregar `langchain-openai` a `backend/requirements.txt` y documentar el bloque Groq + `LLM_PROVIDER` en `.env.example` (sin valores reales).
- [ ] 1.4 Test: con `llm_provider="groq"` `get_llm()` devuelve una instancia de `ChatOpenAI` con el modelo configurado; con `ollama` devuelve `ChatOllama`. Verde.

## 2. Env del MCP y health check

- [ ] 2.1 En `backend/app/services/llm/agent.py:_server_env`, pasar `LLM_PROVIDER` siempre y `OPENAI_API_KEY/OPENAI_BASE_URL/OPENAI_MODEL` sólo si `llm_provider == "groq"`.
- [ ] 2.2 Test: `_server_env()` en modo `ollama` no incluye `OPENAI_API_KEY`; en modo `groq` sí. Verde.
- [ ] 2.3 En `backend/app/main.py` reemplazar `_check_ollama` por `_check_llm` (según proveedor) y renombrar el campo de `/health` a `services.llm`; actualizar los tests de health.

## 3. Quitar PII de las tools del MCP

- [ ] 3.1 En `backend/app/mcp_server.py` eliminar las tools `listar_clientes` y `crear_cliente`.
- [ ] 3.2 En `listar_ventas` reemplazar el `model_dump` por una proyección explícita **sin `notes`** (`id, date, status, items, subtotal, shipping_cost, discount, total, paid, balance`).
- [ ] 3.3 En `crear_venta` quitar el parámetro `notas` y el `notes=` del alta.
- [ ] 3.4 En `backend/app/services/reports.py` (`sales_summary`) no proyectar `notes`.
- [ ] 3.5 Tests: `listar_ventas`, `crear_venta` y `resumen_negocio` no devuelven `notes`; el MCP ya no expone `listar_clientes` ni `crear_cliente`; `consultar_saldo_cliente` y `listar_clientes_pendientes` sólo devuelven `nombre` + montos. Verde.

## 4. Cliente por nombre en el chat

- [ ] 4.1 En `backend/app/services/llm/agent.py` quitar `crear_cliente` de `WRITE_TOOLS` y su rama en `_summary_for`; quitar `notas` del resumen de `crear_venta`.
- [ ] 4.2 Reforzar `resolve_invalid_references`/`check_references` para que un `cliente_id` no-ObjectId se resuelva al id real por nombre único; ambiguo → no adivinar.
- [ ] 4.3 En `assistant.confirm_pending`, si un `cliente_id` no-ObjectId llega sin resolver, intentar resolverlo por el propio valor antes de rechazar (`422` claro si sigue ambiguo).
- [ ] 4.4 Ajustar `_reference_candidates` para no listar `Nombre = id` de clientes.
- [ ] 4.5 Reescribir el `SYSTEM_PROMPT` de `agent.py`: sin `listar_clientes`/`crear_cliente`, cliente siempre por nombre, nunca ids ni datos de contacto, sin `notas`.
- [ ] 4.6 Tests: `crear_venta` propone con un nombre de cliente y queda con el id real resuelto; nombre ambiguo devuelve mensaje seguro sin propuesta; no aparece `crear_cliente` como acción válida. Verde.

## 5. Redacción de PII en la entrada y el historial

- [ ] 5.1 Implementar `redact_pii(text)` en `backend/app/services/llm/guardrails.py` (teléfonos AR, emails, CUIT/CUIL/DNI, `@usuario`, domicilios) reemplazando por `[dato oculto]`; **no** enmascarar nombres.
- [ ] 5.2 Aplicar `redact_pii` al inicio de `assistant.handle_message` y `assistant.stream_message`, antes de clasificar el tema y de persistir; aplicar también a cada mensaje del historial reenviado.
- [ ] 5.3 Tests: un mensaje con teléfono/email/DNI llega al modelo y se persiste con `[dato oculto]`; el nombre del cliente se preserva; un historial con PII previa se redacta antes de reenviarse. Verde.

## 6. Verificación integral

- [ ] 6.1 Correr `ruff format app tests scripts`, `ruff check app tests scripts` y la suite `pytest` del backend en verde (por archivo si la latencia de Atlas lo exige).
- [ ] 6.2 Verificar el SSE (`POST /chat/stream`) en modo `groq`: los eventos `token` llegan y `done` trae la respuesta saneada.
- [ ] 6.3 E2E `python -m scripts.e2e_check` contra Groq: consulta de stock, saldo por nombre y una propuesta de venta con cliente por nombre.
- [ ] 6.4 Revisar el rate limit del chat frente a los límites del free tier y dejar el valor final documentado.

## Workflow follow-up

- Sincronizar el delta a `openspec/specs/ai-chat-assistant/spec.md` cuando la verificación esté verde.
- Confirmar que `docs/CASOS_DE_USO.md` quedó **sin cambios** (entregable validado). El desvío
  respecto de "sin salida de datos a servicios externos" (CU07) queda documentado en el ADR 0007,
  no en el documento de casos de uso.
