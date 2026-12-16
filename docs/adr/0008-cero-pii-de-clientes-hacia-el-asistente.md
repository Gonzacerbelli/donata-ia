# 8. Cero datos personales de clientes hacia el asistente

**Estado:** Aceptada
**Fecha:** 20261030
**Contexto:** Al migrar el asistente a un LLM en la nube (ADR 0007) hay que garantizar que **ningún
dato personal de clientes** salga hacia el proveedor. El relevamiento del código mostró que hoy
`listar_clientes` devuelve `client.model_dump(mode="json")`: nombre, teléfono, email, Instagram,
domicilio y notas. Además `notes` viaja en las ventas y en las agregaciones de reportes. Esa
superficie es incompatible con el escenario cloud.

## Alternativas consideradas

1. **Deshabilitar todo el dominio clientes en el MCP** — cero PII, pero el asistente pierde las
   consultas más útiles (deudas, pendientes, alta de ventas).
2. **Minimizar campos manteniendo las tools operativas** (elegida): el modelo ve `nombre` y montos,
   nunca datos de contacto ni notas.
3. **Seudonimización total (id opaco, nombre rehidratado en el backend)** — cumple "cero PII"
   estricto, pero rompe la operatoria natural ("cargale 5 a Casa & Estilo") y es más invasiva.

## Decisión

Se adopta la **opción 2** con reglas cerradas:

- **Se eliminan del MCP** las tools `listar_clientes` y `crear_cliente`. El alta de clientes se hace
  por la **UI del módulo de clientes**, completando los campos a mano.
- **El cliente se identifica sólo por nombre.** `crear_venta`, `listar_ventas` y
  `consultar_saldo_cliente` reciben el nombre y lo resuelven a un id real con
  `_resolve_client_unique`, que sólo acepta coincidencia **exacta y única** (o un id válido). Si
  hay más de un cliente que coincide, no se adivina: se responde que hace falta el nombre completo.
  El modelo nunca pide ni recibe ids.
- **Se omite `notes` en todo lo que se envía al asistente**: `listar_ventas`, `crear_venta` y
  `resumen_negocio`. Las notas son internas del sistema y no aportan a la operatoria del chat.
- **Se mantienen** `consultar_saldo_cliente` y `listar_clientes_pendientes` (devuelven `nombre`,
  tipo y montos agregados; sin contacto ni notas).
- **Filtro de entrada (`redact_pii`)**: antes de enviar el mensaje al modelo se enmascaran
  teléfonos, emails, CUIT/CUIL/DNI, usuarios de Instagram y domicilios con `[dato oculto]`. El
  **nombre no se enmascara**.
- **Historial redactado**: se persiste y se reenvía exactamente el texto enmascarado que vio el
  modelo, nunca el original.

## Consecuencias

**A favor:** se elimina la fuga de datos de contacto y de notas internas; el asistente sigue
operando con nombre y montos; la regla es verificable con tests (qué campos devuelve cada tool).

**En contra:** el asistente ya no puede dar de alta clientes ni consultar datos de contacto; el
nombre sigue siendo dato personal (exposición residual aceptada, ver ADR 0007); el filtro de
redacción puede enmascarar de más en casos borde (se acepta: falso negativo de privacidad es peor).

**Impacto en el código:** `app/mcp_server.py` (tools y proyecciones), `services/llm/agent.py`
(`WRITE_TOOLS`, resolución de `cliente_id` por nombre, `SYSTEM_PROMPT`, `_summary_for`),
`services/llm/guardrails.py` (`redact_pii`), `services/llm/assistant.py` (aplicación del filtro y
persistencia), `services/reports.py` (sin `notes`), tests asociados.
