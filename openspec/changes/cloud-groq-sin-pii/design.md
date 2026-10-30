# Design

## Context

El acoplamiento a Ollama está concentrado en un único punto: `rag.get_llm()`
(`backend/app/services/llm/rag.py:31`), que instancia `ChatOllama`. El agente
(`agent.run_agent`) lo reusa con `get_llm(temperature=0).bind_tools(tools)` y consume el stream con
`llm.astream`. El RAG (`consultar_documentacion`) corre **dentro del subproceso MCP** y también usa
`get_llm()`, por lo que el proveedor debe propagarse al entorno del subproceso.

Los embeddings (`all-MiniLM-L6-v2`) y Chroma son independientes del modelo de chat: no se tocan.

La fuga de PII está en `mcp_server.listar_clientes` (`client.model_dump(mode="json")`) y en `notes`,
que viaja en ventas y reportes.

Ver `proposal.md` (Why/What) y `specs/ai-chat-assistant/spec.md` (requisitos).

## Goals / Non-Goals

**Goals:**

- Que el asistente funcione con Groq (`openai/gpt-oss-120b`) sin enviar PII de clientes.
- Mantener Ollama como proveedor seleccionable para pruebas locales (rama `main` intacta).
- Que la regla "cero PII" sea verificable con tests, no sólo con prompt.

**Non-Goals:**

- No se cambia el contrato de la API HTTP ni el frontend.
- No se toca `docs/CASOS_DE_USO.md`.
- No se migran los embeddings a la nube.
- No hay ruteo híbrido: en modo cloud **todo** va a Groq.
- No se resuelve el problema del `nombre` como dato personal residual (aceptado en ADR 0007).

## Decisions

### 1. Fábrica de LLM polimórfica por `LLM_PROVIDER`

`rag.get_llm()` pasa a:

```python
def get_llm(temperature: float | None = None):
    temp = settings.llm_temperature if temperature is None else temperature
    if settings.llm_provider == "groq":
        return ChatOpenAI(
            model=settings.openai_model,
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            temperature=temp,
        )
    return ChatOllama(
        model=settings.ollama_model,
        base_url=settings.ollama_base_url,
        temperature=temp,
        num_ctx=settings.ollama_num_ctx,
    )
```

- **Por qué acá:** es el único constructor del chat model; agente y RAG lo heredan sin cambios.
- **Alternativa descartada:** instanciar `ChatOpenAI` en `agent.py` (duplicaría la fábrica y dejaría
  el RAG del MCP apuntando a Ollama).
- `ChatOpenAI` soporta `.bind_tools()` y `.astream()` con el mismo contrato que usa `agent.py`.

### 2. Propagar el proveedor al subproceso MCP (condicionado)

`agent._server_env()` agrega `LLM_PROVIDER` siempre y `OPENAI_API_KEY`/`OPENAI_BASE_URL`/
`OPENAI_MODEL` **sólo si** `llm_provider == "groq"`. Así el RAG del MCP usa el mismo proveedor y en
modo local la key no se propaga al subproceso.

### 3. Eliminar tools de clientes y omitir `notes`

- `mcp_server.py`: se eliminan `listar_clientes` y `crear_cliente`.
- `listar_ventas` deja de hacer `model_dump` y arma una proyección explícita:
  `id, date, status, items, subtotal, shipping_cost, discount, total, paid, balance` (sin `notes`).
- `crear_venta` pierde el parámetro `notas` (no entra ni sale por el chat).
- `reports.sales_summary` no proyecta `notes`.
- `consultar_saldo_cliente` y `listar_clientes_pendientes` quedan igual: ya devuelven `nombre` +
  montos.

### 4. Cliente por nombre en `crear_venta`

La maquinaria de resolución por nombre ya existe (`_match_by_name`, `resolve_invalid_references`,
`_resolve_client`). El cambio es hacerla el **camino principal**:

- El prompt instruye pasar el **nombre** en `cliente_id`.
- `resolve_invalid_references` ya convierte un `cliente_id` inexistente al id del cliente nombrado en
  el mensaje; se refuerza para que también intente resolver cuando el valor **no es un ObjectId**
  (hoy `get_client` devuelve `None`, lo que dispara la resolución).
- `confirm_pending` (`assistant.py`) usa `check_references`; si un `cliente_id` no-ObjectId llegara
  sin resolver, se intenta resolver por el propio valor como hint antes de rechazar. Si sigue
  ambiguo → `422` con "no pude identificar el cliente".
- `_reference_candidates` deja de listar `Nombre = id` para clientes (no se filtran ids al modelo).

### 5. `redact_pii` en la entrada y en el historial

Nueva función en `guardrails.py` con regex para: teléfonos AR (`+54 9 11…`, `11-5555-4444`,
`011…`), emails, CUIT/CUIL/DNI (con/sin guiones), `@usuario` y domicilios (`Av./Calle/… al 1234`).
Reemplaza por `[dato oculto]`. **No** enmascara nombres.

- Se aplica al inicio de `assistant.handle_message` y `assistant.stream_message`, **antes** de
  clasificar el tema y de persistir.
- Se aplica también a cada mensaje del historial reenviado (`prior`), por si hay turnos viejos
  persistidos con PII.
- **Por qué enmascarar y no rechazar:** el usuario puede escribir un teléfono sin querer; bloquear el
  turno rompe la operatoria. Enmascarar preserva la intención y elimina el dato.
- **Alternativa descartada:** confiar en que el usuario no escriba PII (no es una garantía).

### 6. Historial de auditoría redactado

Se persiste exactamente el texto enmascarado que vio el modelo. No se guarda el original. Consecuencia
aceptada: se pierde el dato original del turno, a cambio de coherencia con "cero PII".

### 7. Health check por proveedor

`main._check_ollama` pasa a `_check_llm`: en modo `ollama` pega a `/api/tags`; en modo `groq` verifica
que haya `OPENAI_API_KEY` (y opcionalmente un ping liviano). El campo `services.ollama` pasa a
`services.llm`.

## Risks / Trade-offs

- [El modelo cloud ignora el prompt y pide ids] → la resolución por nombre es determinística en el
  servidor y no depende del modelo.
- [El filtro enmascara de más] → se prioriza el falso positivo de privacidad; tests con casos reales
  del dominio para acotar.
- [Nombre ambiguo] → no se adivina; se pide el nombre completo (mismo criterio que hoy con productos).
- [`ChatOpenAI` no emite `token` igual que `ChatOllama`] → verificar el SSE con un E2E; el contrato de
  chunks (`chunk.content`) es el mismo.
- [Free tier de Groq más restrictivo que 20/min] → verificar y ajustar el rate limit del chat.
- [Tests existentes asumen `listar_clientes`/`crear_cliente`] → se actualizan en la misma tarea.

## Verificación de invariantes de negocio

- **Escrituras sólo con confirmación humana:** sin cambios; `crear_venta` sigue siendo propuesta y se
  ejecuta en `POST /chat/confirm`.
- **Montos enteros / saldo derivado:** sin cambios.
- **Stock atómico:** sin cambios.
- **Sin roles:** sin cambios.
- **Ningún dato personal de clientes al modelo:** se verifica con tests que inspeccionan lo que
  devuelve cada tool y lo que se persiste en el historial.
