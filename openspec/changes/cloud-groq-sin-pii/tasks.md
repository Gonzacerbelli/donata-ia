# Tasks

## 1. Configuración del proveedor de LLM

- [x] 1.1 Agregar en ackend/app/config.py los settings llm_provider (default ollama), openai_api_key, openai_base_url (default https://api.groq.com/openai/v1) y openai_model (default openai/gpt-oss-120b), conservando los ollama_*.
- [x] 1.2 Convertir ackend/app/services/llm/rag.py:get_llm en fábrica polimórfica (ChatOllama o ChatOpenAI según llm_provider), manteniendo la firma get_llm(temperature=None).
- [x] 1.3 Agregar langchain-openai a ackend/requirements.txt y documentar el bloque Groq + LLM_PROVIDER en .env.example (sin valores reales).
- [x] 1.4 Test: con llm_provider="groq" get_llm() devuelve una instancia de ChatOpenAI con el modelo configurado; con ollama devuelve ChatOllama. Verde.

## 2. Env del MCP y health check

- [x] 2.1 En ackend/app/services/llm/agent.py:_server_env, pasar LLM_PROVIDER siempre y OPENAI_API_KEY/OPENAI_BASE_URL/OPENAI_MODEL sólo si llm_provider == "groq".
- [x] 2.2 Test: _server_env() en modo ollama no incluye OPENAI_API_KEY; en modo groq sí. Verde.
- [x] 2.3 En ackend/app/main.py reemplazar _check_ollama por _check_llm (según proveedor) y renombrar el campo de /health a services.llm; actualizar los tests de health.

## 3. Quitar PII de las tools del MCP

- [x] 3.1 En ackend/app/mcp_server.py eliminar las tools listar_clientes y crear_cliente.
- [x] 3.2 En listar_ventas reemplazar el model_dump por una proyección explícita **sin 
otes** (id, date, status, items, subtotal, shipping_cost, discount, total, paid, balance).
- [x] 3.3 En crear_venta quitar el parámetro 
otas y el 
otes= del alta.
- [x] 3.4 En ackend/app/services/reports.py (sales_summary) no proyectar 
otes.
- [x] 3.5 Tests: listar_ventas, crear_venta y esumen_negocio no devuelven 
otes; el MCP ya no expone listar_clientes ni crear_cliente; consultar_saldo_cliente y listar_clientes_pendientes sólo devuelven 
ombre + montos. Verde.

## 4. Cliente por nombre en el chat

- [x] 4.1 En ackend/app/services/llm/agent.py quitar crear_cliente de WRITE_TOOLS y su rama en _summary_for; quitar 
otas del resumen de crear_venta.
- [x] 4.2 Reforzar esolve_invalid_references/check_references para que un cliente_id no-ObjectId se resuelva al id real por nombre único; ambiguo → no adivinar.
- [x] 4.3 En ssistant.confirm_pending, si un cliente_id no-ObjectId llega sin resolver, intentar resolverlo por el propio valor antes de rechazar (422 claro si sigue ambiguo).
- [x] 4.4 Ajustar _reference_candidates para no listar Nombre = id de clientes.
- [x] 4.5 Reescribir el SYSTEM_PROMPT de gent.py: sin listar_clientes/crear_cliente, cliente siempre por nombre, nunca ids ni datos de contacto, sin 
otas.
- [x] 4.6 Tests: crear_venta propone con un nombre de cliente y queda con el id real resuelto; nombre ambiguo devuelve mensaje seguro sin propuesta; no aparece crear_cliente como acción válida. Verde.

## 5. Redacción de PII en la entrada y el historial

- [x] 5.1 Implementar edact_pii(text) en ackend/app/services/llm/guardrails.py (teléfonos AR, emails, CUIT/CUIL/DNI, @usuario, domicilios) reemplazando por [dato oculto]; **no** enmascarar nombres.
- [x] 5.2 Aplicar edact_pii al inicio de ssistant.handle_message y ssistant.stream_message, antes de clasificar el tema y de persistir; aplicar también a cada mensaje del historial reenviado.
- [x] 5.3 Tests: un mensaje con teléfono/email/DNI llega al modelo y se persiste con [dato oculto]; el nombre del cliente se preserva; un historial con PII previa se redacta antes de reenviarse. Verde.

## 6. Verificación integral

- [x] 6.1 Correr uff format app tests scripts, uff check app tests scripts y la suite pytest del backend en verde (por archivo si la latencia de Atlas lo exige).
- [x] 6.2 Verificar el SSE (POST /chat/stream) en modo groq: los eventos 	oken llegan y done trae la respuesta saneada. (cubierto por scripts/e2e_check.py contra Groq real)
- [x] 6.3 E2E python -m scripts.e2e_check contra Groq: consulta de stock, saldo por nombre y una propuesta de venta con cliente por nombre.
- [x] 6.4 Revisar el rate limit del chat frente a los límites del free tier y dejar el valor final documentado. (código distingue 429 del proveedor con mensaje claro; RATE_LIMIT_CHAT queda configurable por env — ajustar según cuota real de Groq)

## Workflow follow-up

- Sincronizar el delta a openspec/specs/ai-chat-assistant/spec.md cuando la verificación esté verde.
- Confirmar que docs/CASOS_DE_USO.md quedó **sin cambios** (entregable validado). El desvío
  respecto de "sin salida de datos a servicios externos" (CU07) queda documentado en el ADR 0007,
  no en el documento de casos de uso.
