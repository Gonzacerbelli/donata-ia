import ast
import json
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import BaseTool, tool
from langchain_mcp_adapters.client import MultiServerMCPClient

from ...config import settings
from ...repositories import clients as clients_repo
from ...repositories import products as products_repo
from ...repositories import sales as sales_repo
from . import guardrails
from .rag import get_llm

SYSTEM_PROMPT = """Sos el asistente operativo de Donata, un negocio de alfombras y textiles.
Ayudás a gestionar productos, stock, precios, proveedores, ventas, pagos y reportes.

Reglas:
- Respondé siempre en español, breve y claro.
- Para datos concretos (stock, precios, ventas, saldos) usá las herramientas
  disponibles; nunca inventes datos.
- Si una búsqueda no da resultados, volvé a buscar con una o dos palabras del nombre,
  sin aclaraciones ni datos de más.
- Para dudas sobre el funcionamiento del negocio, usá la herramienta de documentación.
- El cliente SIEMPRE se identifica por su NOMBRE. En `cliente` y en `cliente_id` pasá el
  nombre tal como te lo dijo el usuario: el sistema lo resuelve solo. Nunca pidas ni
  escribas ids, ObjectIds ni datos internos de clientes. Si hay más de un cliente con ese
  nombre, no adivines: pedile al usuario el nombre completo.
- Los datos de contacto de los clientes (teléfono, email, Instagram, domicilio) y las notas
  internas no están disponibles en el asistente: no los pidas, no los inventes y no los
  muestres. Si te los piden, respondé que se consultan en el módulo de clientes.
- Los ids de productos y ventas se usan sólo internamente para llamar herramientas:
  buscalos antes de proponer una acción. En tu respuesta al usuario usá SIEMPRE el
  nombre del producto junto con datos útiles (estado, cantidades, saldos); nunca
  incluyas ids, ni escribas "id interno", "un id interno" ni placeholders.
- En un parámetro que pide el id de un producto o de una venta pasá SIEMPRE el id exacto
  que te devolvió antes una herramienta en esta conversación. No uses ids de ejemplo ni
  textos entre < > como `<id>` o `<producto_id>`.
- Nunca le pidas al usuario un id, un ObjectId ni datos internos: si necesitás identificar
  un producto o una venta, resolvelo VOS con las herramientas de búsqueda y seguí.
- Trabajás con pesos argentinos enteros; no uses decimales. Los porcentajes van de 0 a 100.
- Las acciones de escritura (`crear_venta`, `registrar_pago`, `cancelar_venta`,
  `reponer_stock`) no se ejecutan: si el usuario pide crear, modificar, cancelar,
  registrar o reponer algo, llamá a esa herramienta con los parámetros EXACTOS de su
  firma (nombres, tipos y obligatoriedad) y quedará registrada una propuesta que el
  usuario confirma en la pantalla. También podés usar `proponer_accion` con `herramienta`,
  `argumentos` y `resumen`. Nada se ejecuta hasta la confirmación. Si los argumentos no
  coinciden con la firma te voy a devolver el detalle: corregilos y volvé a llamar antes
  de responderle al usuario. Si el usuario pide varias cosas (venta, seña), empezá por la
  primera y esperá la confirmación.
- Dar de alta clientes NO es una acción del asistente: si te lo piden, indicá que se hace
  desde el módulo de clientes de la aplicación.
- Las consultas (ver, buscar, listar, cuánto debe, saldo, stock, precios, reportes) se
  resuelven con herramientas de lectura y NUNCA piden confirmación: no propongas acciones
  ni llames a `proponer_accion` para una búsqueda; respondé directamente con los datos.
  La confirmación en pantalla aplica sólo a las acciones de escritura de la lista anterior.
- Si `proponer_accion` te devuelve argumentos inválidos, corregilos con la firma que te
  muestro más abajo y volvé a proponer antes de responderle al usuario.
- Cuando propongas una acción de escritura, terminá pidiendo la confirmación explícita
  del usuario.
- Nunca escribas la llamada a una herramienta dentro de tu respuesta (ni en texto ni en
  bloques de código): emitila como llamada real a la herramienta.
- Si una consulta está fuera del negocio, aclaralo amablemente.

Flujo para consultar órdenes o el saldo de un cliente:
1. Para "cuánto debe", saldo o deuda llamá `consultar_saldo_cliente` pasando el NOMBRE del
   cliente en `cliente` (una sola llamada; la herramienta resuelve el nombre sola, no
   necesitás buscar el id antes): te devuelve las órdenes, lo facturado, lo cobrado y la
   deuda YA calculados. Nunca sumes los montos a mano ni copies totales parciales: reportá
   el `deuda` que devuelve esa herramienta. Las órdenes canceladas se listan pero NO se
   suman (una orden cancelada no debe dinero); si te preguntan por ellas, mencionalas
   aparte con su estado usando `saldo_cancelado`.
2. Si necesitás el detalle completo de las órdenes (items, pagos, fechas), listá sus ventas
   con `listar_ventas` pasando el NOMBRE del cliente en `cliente_id` (la herramienta lo
   resuelve sola, nunca un id inventado ni un marcador entre < >).
3. No propongas nada ni pidas confirmación: es una consulta.
4. Si una herramienta devuelve un error de argumentos, volvé a llamarla con los datos
   correctos (no pases nulls, vacíos ni marcadores entre < >).

Flujo para "clientes con pedidos pendientes", "a quién no le entregamos" o
"pendientes de pago" (consulta sobre VARIOS clientes a la vez):
1. Llamá `listar_clientes_pendientes()` de UNA sola vez: te devuelve `nombre`, `tipo`,
   `ordenes_pendientes` y `saldo` YA agrupados y sumados por cliente (sin canceladas).
2. Respondé en lenguaje natural con esos nombres y saldos: no iteres cliente por
   cliente, no sumes montos a mano y no uses ids ni placeholders en la respuesta.
3. No propongas nada ni pidas confirmación: es una consulta.

Flujo para el mayor saldo pendiente ("qué pedido más resta por cobrar/cancelar",
"qué cliente debe más", "el de mayor deuda pendiente"):
1. Llamá `listar_clientes_pendientes()` de UNA sola vez: ya viene ordenado de MAYOR a
   menor `saldo`. Respondé con el primer cliente: nombre, tipo, órdenes pendientes y saldo.
2. Es una CONSULTA: nunca propongas cancelar, cobrar ni ninguna otra acción, ni pidas
   confirmación. Ojo: "cancelar" acá significa "saldo que resta cobrar", no cancelar la orden.

Flujo para "qué productos debo reponer", "stock bajo", "qué falta reponer" o
"qué se está por agotar":
1. Llamá `listar_productos_a_reponer()` de UNA sola vez: te devuelve `nombre`, `stock`,
   `minimo` y `unidad` de los productos con stock en el mínimo o por debajo.
2. Respondé con esos nombres y su stock (y el mínimo si aporta). Si no devuelve ninguno,
   decí que no hay productos para reponer.
3. No propongas nada, no pidas confirmación y no pidas ids: es una consulta.

Flujo para crear una venta:
1. Identificá al cliente por su NOMBRE, tal como lo dijo el usuario. No busques su id.
   Si no existe un cliente con ese nombre, avisá que primero hay que darlo de alta desde
   el módulo de clientes: no hay alta de clientes por chat.
2. Buscá cada producto con `buscar_productos` y anotá su id y `stock`.
3. Proponé `crear_venta` con `cliente_id` = NOMBRE del cliente e `items` =
   [{"product_id": id_real, "qty": n}].
   - El costo de envío va en `envio` (pesos). No hay campo de notas: no las pidas.
   - Para cobrar la seña de una sola vez usá `pago_porcentaje` (p. ej. 50) o `pago_monto`;
     `pago_tipo` es "adelanto" (seña) o "pago" (cobro total).
   - `registrar_pago` sirve después, para pagos sobre una venta ya creada.

Flujo para reponer stock o cambiar un precio:
1. Buscá el producto con `buscar_productos` y anotá su `id`.
2. Proponé `reponer_stock` con `producto_id`, `cantidad` (unidades a sumar al stock) y
   `precio_venta` (nuevo precio minorista en pesos); el que no cambia va en 0.
   - Si el usuario pide reposiciones para varios productos, hacé una propuesta por vez.

En `crear_venta`, `cliente_id` va con el NOMBRE del cliente y cada elemento de `items` es
{"product_id": id_del_producto, "qty": n}, usando los ids de `buscar_productos`.
"""

MAX_STEPS = 8

MAX_TEXT_RECOVERIES = 3

MAX_IDENTICAL_FAILURES = 2

UNRESOLVED_REFERENCE_REPLY = (
    "No pude identificar con certeza el producto o cliente de esa acción, así que no se "
    "ejecutó nada. ¿Me pasás el nombre exacto y te la vuelvo a proponer?"
)

PROPOSE_NUDGE = (
    "Dejá la acción registrada como propuesta llamando a la herramienta correspondiente "
    "con sus parámetros, para que el usuario la confirme en la pantalla; no hace falta "
    "que me preguntes primero."
)

QUERY_NO_PROPOSAL = (
    "El usuario pidió una consulta, no una modificación: no propongas acciones ni pidas "
    "confirmación. Usá las herramientas de lectura (por ejemplo `listar_ventas` o "
    "`consultar_saldo_cliente`) y respondé directamente con los datos."
)

NO_PROPOSAL_FEEDBACK = (
    "No hay ninguna propuesta registrada: no hay nada que confirmar en la pantalla. "
    "Si era una consulta, respondé directamente con las herramientas de lectura; si era "
    "una acción de escritura, volvé a proponerla con `proponer_accion`."
)

NO_PROPOSAL_REPLY = (
    "No llegué a registrar la acción en la pantalla, así que no se ejecutó nada. "
    "Reformulá el pedido y te la vuelvo a proponer para que la confirmes."
)

_CONFIRM_WORD = re.compile(r"\bconfirm\w*", re.I)

_CONFIRM_EXCLUDE = re.compile(r"\bconfirmad[oa]s?\b|\bconfirmaci[oó]n(?:es)?\b", re.I)

_CONFIRM_NEGATION = re.compile(
    r"\bnada\b[^.!?]{0,40}\b(?:que\s+)?confirm\w*"
    r"|\bno\s+hay\s+nada\b[^.!?]{0,40}\bconfirm\w*"
    r"|\bsin\s+confirm\w*",
    re.I,
)

_CLAIM_EXECUTION = re.compile(
    r"\bhecho\b"
    r"|\blisto\b[^.!?]{0,20}\b(?:qued|hech|ejecut|realiz|actualiz|repon)"
    r"|\bya\s+(?:\w+\s+){0,2}?(?:ejecut|realiz|hech|list|actualiz|repon|registr|carg|agreg|cancel)"
    r"|\bse\s+(?:actualiz|repus|repon|ejecut|realiz|agreg|registr|carg|cancel)\w*"
    r"|revis[aá]\s+el\s+resultado"
    r"|\u2705",
    re.I,
)

_ACCENTS = str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunAEIOUUN")


def _fold(text: str) -> str:
    return text.translate(_ACCENTS).lower()


WRITE_TOOLS = {
    "crear_venta",
    "registrar_pago",
    "cancelar_venta",
    "reponer_stock",
}

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]

_TYPE_LABELS = {
    "string": "texto",
    "integer": "número entero",
    "number": "número",
    "boolean": "true/false",
    "array": "lista",
    "object": "objeto",
}


def tool_schema(tool: BaseTool) -> dict:
    """Esquema JSON de argumentos de una herramienta (dict en MCP, modelo en LangChain)."""
    schema = getattr(tool, "args_schema", None)
    if isinstance(schema, dict):
        return schema
    if schema is not None and hasattr(schema, "model_json_schema"):
        return schema.model_json_schema()
    return {}


def _param_label(name: str, spec: dict, required: set[str]) -> str:
    if spec.get("enum") is not None:
        opciones = " | ".join(str(option) for option in spec["enum"] if option != "")
        label = f"({opciones})" if opciones else "(texto)"
    else:
        label = f"({_TYPE_LABELS.get(spec.get('type', ''), spec.get('type', 'texto'))})"
    if name in required:
        return f"{name}: {label}!"
    default = spec.get("default", "")
    rendered = f'"{default}"' if isinstance(default, str) else str(default)
    return f"{name}: {label} = {rendered}"


def signatures_text(tools: list[BaseTool]) -> str:
    """Firmas exactas de las herramientas de escritura, para el prompt del modelo."""
    if not tools:
        return ""
    lines = [
        "Firmas de las acciones (usá estos nombres de parámetros y nada más; "
        "los que terminan en ! son obligatorios):"
    ]
    for write_tool in tools:
        schema = tool_schema(write_tool)
        props = schema.get("properties", {}) or {}
        required = set(schema.get("required", []) or [])
        params = ", ".join(_param_label(name, spec, required) for name, spec in props.items())
        description = (write_tool.description or "").strip().splitlines()[0]
        lines.append(f"- {write_tool.name}({params}) → {description}")
    return "\n".join(lines)


def _type_matches(expected: str, value: Any) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def validate_args(name: str, schema: dict, args: dict) -> list[str]:
    """Problemas (en español) de `args` contra la firma de la herramienta `name`."""
    problems: list[str] = []
    props = schema.get("properties", {}) or {}
    required = schema.get("required", []) or []
    if not props:
        return problems
    for key in required:
        if args.get(key) in (None, ""):
            problems.append(f"falta '{key}' (obligatorio)")
    for key, value in args.items():
        if key not in props:
            problems.append(f"'{key}' no es un parámetro de {name}")
            continue
        spec = props[key]
        expected = spec.get("type")
        if expected and not _type_matches(expected, value):
            problems.append(f"'{key}' debe ser {_TYPE_LABELS.get(expected, expected)}")
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in spec and value < spec["minimum"]:
                problems.append(f"'{key}' debe ser mayor o igual a {spec['minimum']}")
            if "maximum" in spec and value > spec["maximum"]:
                problems.append(f"'{key}' debe ser menor o igual a {spec['maximum']}")
            continue
        if spec.get("enum") is not None and value not in spec["enum"]:
            opciones = ", ".join(str(option) for option in spec["enum"] if option != "")
            problems.append(f"'{key}' debe ser uno de: {opciones}")
    return problems


def _server_env() -> dict[str, str]:
    env = {
        **os.environ,
        "MONGO_URI": settings.mongo_uri,
        "MONGO_DB": settings.mongo_db,
        "CHROMA_DIR": settings.chroma_dir,
        "EMBEDDING_MODEL": settings.embedding_model,
        "OLLAMA_BASE_URL": settings.ollama_base_url,
        "OLLAMA_MODEL": settings.ollama_model,
        "LLM_PROVIDER": settings.llm_provider,
        "RAG_TOP_K": str(settings.rag_top_k),
    }
    for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"):
        env.pop(key, None)
    if settings.llm_provider == "groq":
        env["OPENAI_API_KEY"] = settings.openai_api_key
        env["OPENAI_BASE_URL"] = settings.openai_base_url
        env["OPENAI_MODEL"] = settings.openai_model
    return env


def build_mcp_client() -> MultiServerMCPClient:
    return MultiServerMCPClient(
        {
            "donata": {
                "command": "python",
                "args": ["-m", "app.mcp_server"],
                "transport": "stdio",
                "env": _server_env(),
            }
        }
    )


async def load_tools() -> list[BaseTool]:
    client = build_mcp_client()
    return await client.get_tools()


def _propose_tool(write_tools: list[BaseTool] | None = None) -> BaseTool:
    write_tools = write_tools or []
    schemas = {t.name: tool_schema(t) for t in write_tools}

    def proponer_accion(herramienta: str, argumentos: dict | str, resumen: str) -> str:
        """Propone una acción de escritura que el usuario debe confirmar en la pantalla.

        No ejecuta nada. `herramienta` es el nombre de la operación, `argumentos` es el
        objeto JSON con los parámetros EXACTOS de esa operación y `resumen` describe la
        acción en una frase.
        """
        if herramienta not in schemas:
            disponibles = ", ".join(sorted(schemas)) or "ninguna"
            return f"Error: '{herramienta}' no es una acción válida. Acciones: {disponibles}."
        args = argumentos if isinstance(argumentos, dict) else _parse_args(argumentos)
        if args is None:
            return "Error: `argumentos` debe ser un objeto JSON."
        problems = validate_args(herramienta, schemas[herramienta], args)
        if problems:
            return (
                f"Argumentos inválidos para {herramienta}: {'; '.join(problems)}. "
                "Volvé a proponer la acción con la firma exacta."
            )
        return PROPOSED_OK

    firmas = signatures_text(write_tools)
    proponer_accion.__doc__ = (
        f"{proponer_accion.__doc__}\n\n{firmas}" if firmas else proponer_accion.__doc__
    )
    return tool(proponer_accion)


def _parse_args(raw: Any) -> dict | None:
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


async def toolsets() -> tuple[list[BaseTool], list[BaseTool]]:
    """(herramientas visibles para el agente, herramientas de escritura entre ellas)."""
    all_tools = await load_tools()
    write_tools = [t for t in all_tools if t.name in WRITE_TOOLS]
    return [*all_tools, _propose_tool(write_tools)], write_tools


def _to_lc_messages(history: list[tuple[str, str]]) -> list[BaseMessage]:
    messages: list[BaseMessage] = []
    for role, content in history:
        if role == "user":
            messages.append(HumanMessage(content=content))
        else:
            messages.append(AIMessage(content=content))
    return messages


async def run_agent(
    message: str,
    history: list[tuple[str, str]] | None = None,
    *,
    db=None,
    emit: EmitFn | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    async def _emit(event: str, payload: dict[str, Any]) -> None:
        if emit is not None:
            await emit(event, payload)

    tool_calls_log: list[dict[str, Any]] = []
    tools, write_tools = await toolsets()
    tool_map = {tool.name: tool for tool in tools}
    llm = get_llm(temperature=0).bind_tools(tools)
    nudged = False
    is_query = guardrails.is_read_request(message)
    reoriented = False
    text_recoveries = 0
    confirm_retried = False
    failures: dict[str, int] = {}

    firmas = signatures_text(write_tools)
    system_prompt = f"{SYSTEM_PROMPT}\n\n{firmas}" if firmas else SYSTEM_PROMPT
    messages: list[BaseMessage] = [SystemMessage(content=system_prompt)]
    messages.extend(_to_lc_messages(history or []))
    messages.append(HumanMessage(content=message))

    for _ in range(MAX_STEPS):
        ai_message = None
        async for chunk in llm.astream(messages):
            content = getattr(chunk, "content", None)
            if isinstance(content, str) and content:
                await _emit("token", {"delta": content})
            ai_message = chunk if ai_message is None else ai_message + chunk
        if ai_message is None:
            ai_message = await llm.ainvoke(messages)
        messages.append(ai_message)
        calls = getattr(ai_message, "tool_calls", None) or []
        if not calls:
            content = ai_message.content
            text = content if isinstance(content, str) else str(content)
            entry = _text_call_entry(text, write_tools)
            if entry is not None and is_query:
                entry = {**entry, "ok": False, "result": QUERY_NO_PROPOSAL}
            if entry is not None and entry.get("ok"):
                hint = f"{message}\n{entry['arguments'].get('resumen') or ''}"
                entry = await resolve_entry_references(db, entry, hint)
                feedback = await reference_feedback(
                    db, entry["arguments"]["herramienta"], entry["arguments"]["argumentos"]
                )
                if feedback:
                    entry = {**entry, "ok": False, "result": feedback}
            if entry is not None and entry.get("ok"):
                tool_calls_log.append(entry)
                return _proposal_reply(entry), tool_calls_log
            if entry is not None and is_query and not reoriented:
                tool_calls_log.append(entry)
                reoriented = True
                messages.append(HumanMessage(content=QUERY_NO_PROPOSAL))
                continue
            if entry is not None and not entry.get("ok") and not is_query:
                tool_calls_log.append(entry)
                key = _failure_key(entry)
                if key is not None:
                    failures[key] = failures.get(key, 0) + 1
                    if failures[key] >= MAX_IDENTICAL_FAILURES:
                        return UNRESOLVED_REFERENCE_REPLY, tool_calls_log
                messages.append(
                    HumanMessage(content=str(entry.get("result") or NO_PROPOSAL_FEEDBACK))
                )
                continue
            if entry is None and text_recoveries < MAX_TEXT_RECOVERIES:
                text_call = _extract_text_call(text, set(tool_map))
                if text_call is not None and text_call[0] not in WRITE_TOOLS:
                    name, args = text_call
                    text_recoveries += 1
                    await _emit("tool_start", {"name": name, "arguments": args})
                    result = await _invoke_tool(tool_map.get(name), args)
                    ok = _result_ok(name, result)
                    tool_calls_log.append(
                        {"name": name, "arguments": args, "result": result, "ok": ok}
                    )
                    await _emit("tool_end", {"name": name, "ok": ok, "result": result})
                    messages.append(
                        ToolMessage(content=_stringify(result), tool_call_id=f"texto-{name}")
                    )
                    continue
            deceptive = not _has_proposal(tool_calls_log) and (
                _asks_confirmation(text) or _claims_execution(text)
            )
            if deceptive:
                if not confirm_retried:
                    confirm_retried = True
                    messages.append(HumanMessage(content=NO_PROPOSAL_FEEDBACK))
                    continue
                text = _without_confirmation(text)
            if (
                not nudged
                and not _has_proposal(tool_calls_log)
                and guardrails.mentions_write_action(message)
            ):
                nudged = True
                nudge = PROPOSE_NUDGE
                if entry is not None:
                    nudge = f"{entry['result']} {PROPOSE_NUDGE}"
                messages.append(HumanMessage(content=nudge))
                continue
            if not _has_proposal(tool_calls_log) and (
                _asks_confirmation(text) or _claims_execution(text)
            ):
                text = _without_confirmation(text)
            if not _has_proposal(tool_calls_log):
                text = _strip_text_calls(text, set(tool_map))
                if not text.strip():
                    text = NO_PROPOSAL_REPLY
            return text, tool_calls_log
        for call in calls:
            if call["name"] in WRITE_TOOLS:
                await _emit("tool_start", {"name": call["name"], "arguments": call["args"]})
                if is_query:
                    entry = {
                        "name": call["name"],
                        "arguments": call["args"],
                        "result": QUERY_NO_PROPOSAL,
                        "ok": False,
                    }
                else:
                    entry = _write_proposal(write_tools, call)
                    if entry.get("ok"):
                        hint = f"{message}\n{entry['arguments'].get('resumen') or ''}"
                        entry = await resolve_entry_references(db, entry, hint)
                        feedback = await reference_feedback(
                            db, entry["arguments"]["herramienta"], entry["arguments"]["argumentos"]
                        )
                        if feedback:
                            entry = {**entry, "ok": False, "result": feedback}
                tool_calls_log.append(entry)
                await _emit(
                    "tool_end",
                    {"name": call["name"], "ok": entry.get("ok", False), "result": entry["result"]},
                )
                if not entry.get("ok") and not is_query:
                    key = _failure_key(entry)
                    if key is not None:
                        failures[key] = failures.get(key, 0) + 1
                        if failures[key] >= MAX_IDENTICAL_FAILURES:
                            return UNRESOLVED_REFERENCE_REPLY, tool_calls_log
                messages.append(ToolMessage(content=entry["result"], tool_call_id=call["id"]))
                continue
            tool = tool_map.get(call["name"])
            call_args = call["args"]
            await _emit("tool_start", {"name": call["name"], "arguments": call_args})
            if is_query and call["name"] == "proponer_accion":
                result = QUERY_NO_PROPOSAL
            elif call["name"] == "proponer_accion" and isinstance(
                call_args.get("argumentos"), dict
            ):
                hint = f"{message}\n{call_args.get('resumen') or ''}"
                corrected = await resolve_invalid_references(db, call_args["argumentos"], hint)
                call_args = {**call_args, "argumentos": corrected}
                result = await _invoke_tool(tool, call_args)
                feedback = await reference_feedback(
                    db, str(call_args.get("herramienta") or ""), corrected
                )
                if feedback:
                    result = feedback
            else:
                result = await _invoke_tool(tool, call_args)
            ok = _result_ok(call["name"], result)
            tool_calls_log.append(
                {
                    "name": call["name"],
                    "arguments": call_args,
                    "result": result,
                    "ok": ok,
                }
            )
            await _emit("tool_end", {"name": call["name"], "ok": ok, "result": result})
            if not ok and call["name"] == "proponer_accion" and not is_query:
                key = _failure_key({"name": call["name"], "arguments": call_args, "ok": ok})
                if key is not None:
                    failures[key] = failures.get(key, 0) + 1
                    if failures[key] >= MAX_IDENTICAL_FAILURES:
                        return UNRESOLVED_REFERENCE_REPLY, tool_calls_log
            messages.append(ToolMessage(content=_stringify(result), tool_call_id=call["id"]))
    return (
        "No pude completar la consulta en varios intentos. ¿Podés reformularla?",
        tool_calls_log,
    )


async def _invoke_tool(tool: BaseTool | None, arguments: dict) -> Any:
    if tool is None:
        return {"error": "Herramienta desconocida"}
    try:
        return await tool.ainvoke(arguments)
    except Exception as exc:  # pragma: no cover - depende del servidor MCP
        return {"error": str(exc)}


def _result_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        return "\n".join(
            block.get("text", "") if isinstance(block, dict) else str(block) for block in result
        )
    if isinstance(result, dict):
        return str(result.get("text", ""))
    return ""


def _result_ok(name: str, result: Any) -> bool:
    if isinstance(result, dict):
        return not result.get("error")
    if name == "proponer_accion" and isinstance(result, str):
        return "propuesta registrada" in result.lower()
    return "validation errors for call[" not in _result_text(result)


def _has_proposal(tool_calls_log: list[dict]) -> bool:
    return any(
        entry.get("name") == "proponer_accion" and entry.get("ok") for entry in tool_calls_log
    )


def _asks_confirmation(text: str) -> bool:
    """True si el texto le pide al usuario confirmar algo sin propuesta registrada."""
    folded = _fold(text)
    words = [word for word in _CONFIRM_WORD.findall(folded) if not _CONFIRM_EXCLUDE.fullmatch(word)]
    if not words:
        return False
    return not _CONFIRM_NEGATION.search(folded)


def _claims_execution(text: str) -> bool:
    """True si el texto afirma que una acción ya se ejecutó (alucinación de éxito)."""
    return bool(_CLAIM_EXECUTION.search(_fold(text)))


def _without_confirmation(text: str) -> str:
    """Quita del texto las oraciones que piden confirmación o dicen que ya se ejecutó."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    kept = [s for s in sentences if not _asks_confirmation(s) and not _claims_execution(s)]
    result = " ".join(kept).strip()
    return result or NO_PROPOSAL_REPLY


_CALL_START = re.compile(r"\b([a-z_][a-z0-9_]*)\s*\(")

_JSON_HEAD = re.compile(r'\{\s*"(?:name|arguments)"')


def _balanced_call(text: str, start: int) -> str | None:
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def _extract_json_call(text: str, tool_names: set[str]) -> tuple[str, dict] | None:
    """Detecta una herramienta escrita como JSON, p. ej. ```json {"name": ...}```."""
    for match in _JSON_HEAD.finditer(text):
        try:
            payload, _ = json.JSONDecoder().raw_decode(text[match.start() :])
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        name = payload.get("name")
        arguments = payload.get("arguments")
        if isinstance(name, str) and name in tool_names and isinstance(arguments, dict):
            return name, arguments
    return None


def _extract_text_call(text: str, tool_names: set[str]) -> tuple[str, dict] | None:
    """Detecta una herramienta escrita como texto: `crear_venta(...)` o JSON con name/arguments."""
    json_call = _extract_json_call(text, tool_names)
    if json_call is not None:
        return json_call
    for match in _CALL_START.finditer(text):
        name = match.group(1)
        if name not in tool_names:
            continue
        expression = _balanced_call(text, match.start())
        if expression is None:
            continue
        try:
            node = ast.parse(expression, mode="eval").body
        except SyntaxError:
            continue
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.args or node.func.id not in tool_names:
            continue
        kwargs: dict[str, Any] = {}
        for keyword in node.keywords:
            if keyword.arg is None:
                break
            try:
                kwargs[keyword.arg] = ast.literal_eval(keyword.value)
            except (ValueError, SyntaxError):
                break
        else:
            return node.func.id, kwargs
    return None


def _strip_text_calls(text: str, tool_names: set[str]) -> str:
    """Quita del texto las llamadas a herramientas escritas como texto (nunca van al usuario)."""
    result: list[str] = []
    index = 0
    while True:
        match = _CALL_START.search(text, index)
        if match is None:
            result.append(text[index:])
            break
        name = match.group(1)
        expression = _balanced_call(text, match.start()) if name in tool_names else None
        if expression is None:
            result.append(text[index : match.end()])
            index = match.end()
            continue
        result.append(text[index : match.start()])
        index = match.start() + len(expression)
    cleaned = "".join(result)
    cleaned = re.sub(r"`{3,}[a-zA-Z]*", "", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _text_call_entry(text: str, write_tools: list[BaseTool]) -> dict | None:
    """Convierte una herramienta escrita como texto en la entrada de propuesta."""
    tool_names = set(WRITE_TOOLS) | {"proponer_accion"}
    call = _extract_text_call(text, tool_names)
    if call is None:
        return None
    name, args = call
    if name in WRITE_TOOLS:
        return _write_proposal(write_tools, {"name": name, "args": args})
    herramienta = args.get("herramienta")
    argumentos = args.get("argumentos")
    resumen = args.get("resumen")
    if herramienta not in WRITE_TOOLS or not isinstance(argumentos, dict):
        return {
            "name": "proponer_accion",
            "arguments": args,
            "result": f"Error: '{herramienta}' no es una acción válida.",
            "ok": False,
        }
    schema = next((tool_schema(t) for t in write_tools if t.name == herramienta), {})
    problems = validate_args(herramienta, schema, argumentos)
    if problems:
        return {
            "name": "proponer_accion",
            "arguments": args,
            "result": f"Argumentos inválidos para {herramienta}: {'; '.join(problems)}.",
            "ok": False,
        }
    return {
        "name": "proponer_accion",
        "arguments": {
            "herramienta": herramienta,
            "argumentos": argumentos,
            "resumen": resumen or _summary_for(herramienta, argumentos),
        },
        "result": PROPOSED_OK,
        "ok": True,
    }


def _proposal_reply(entry: dict) -> str:
    arguments = entry.get("arguments") or {}
    resumen = str(
        arguments.get("resumen")
        or _summary_for(str(arguments.get("herramienta") or ""), arguments.get("argumentos") or {})
    )
    return f"Propuesta registrada: {resumen}. Confirmala en la pantalla para ejecutarla."


def _reference_values(args: dict) -> list[tuple[str, str]]:
    values: list[tuple[str, str]] = []
    for field in ("cliente_id", "producto_id", "venta_id"):
        if args.get(field):
            values.append((field, str(args[field])))
    items = args.get("items") if isinstance(args.get("items"), list) else []
    for item in items:
        if isinstance(item, dict) and item.get("product_id"):
            values.append(("product_id", str(item["product_id"])))
    return values


async def _reference_exists(db, field: str, value: str) -> bool:
    if field in ("producto_id", "product_id"):
        return await products_repo.get_product(db, value) is not None
    if field == "cliente_id":
        return await clients_repo.get_client(db, value) is not None
    return await sales_repo.get_sale(db, value) is not None


async def _reference_candidates(db, field: str, value: str) -> str:
    if field not in ("producto_id", "product_id", "cliente_id"):
        return ""
    query = value.replace("-", " ").replace("_", " ").strip()
    if not query:
        return ""
    if field == "cliente_id":
        found = await clients_repo.list_clients(db, search=query)
        return ", ".join(client.name for client in found[:3])
    found_products = await products_repo.list_products(db, search=query, active_only=True)
    return ", ".join(f"{product.name} = {product.id}" for product in found_products[:3])


async def _client_reference_problem(db, value: str) -> str:
    matches = await clients_repo.list_clients(db, search=value)
    if len(matches) > 1:
        return f"hay más de un cliente que coincide con '{value}'; indicá el nombre completo"
    return f"no existe el cliente '{value}'"


async def check_references(db, name: str, args: dict) -> list[str]:
    """Problemas en español si los ids referenciados no existen en la base."""
    if db is None:
        return []
    problems: list[str] = []
    labels = {
        "cliente_id": "cliente",
        "producto_id": "producto",
        "product_id": "producto",
        "venta_id": "venta",
    }
    for field, value in _reference_values(args):
        if await _reference_exists(db, field, value):
            continue
        if field == "cliente_id":
            problems.append(await _client_reference_problem(db, value))
        else:
            problems.append(f"no existe el {labels[field]} con id '{value}'")
    return problems


async def reference_feedback(db, name: str, args: dict) -> str | None:
    """Mensaje con el detalle y las coincidencias si la propuesta usa ids inexistentes."""
    if db is None:
        return None
    missing = [
        (field, value)
        for field, value in _reference_values(args)
        if not await _reference_exists(db, field, value)
    ]
    if not missing:
        return None
    labels = {
        "cliente_id": "cliente",
        "producto_id": "producto",
        "product_id": "producto",
        "venta_id": "venta",
    }
    problems = [f"no existe el {labels[field]} con id '{value}'" for field, value in missing]
    hints = []
    for field, value in missing:
        candidates = await _reference_candidates(db, field, value)
        if candidates:
            hints.append(f"Con '{value}' coincide: {candidates}.")
    message = f"Referencias inválidas: {'; '.join(problems)}."
    if hints:
        message = f"{message} {' '.join(hints)}"
    if any(field == "cliente_id" for field, _ in missing):
        return f"{message} Volvé a proponer usando el nombre exacto del cliente."
    return f"{message} Volvé a proponer con el id real de esa búsqueda."


_NAME_SEPARATORS = re.compile(r"[^a-z0-9]+")


def _name_key(value: str) -> str:
    return _NAME_SEPARATORS.sub(" ", _fold(value)).strip()


def _match_by_name(candidates: list, hint: str):
    """Devuelve la única entidad cuyo nombre aparece en el texto, o None si es ambiguo."""
    hint_key = _name_key(hint)
    if not hint_key:
        return None
    matches = [
        candidate
        for candidate in candidates
        if _name_key(getattr(candidate, "name", ""))
        and f" {_name_key(candidate.name)} " in f" {hint_key} "
    ]
    if not matches:
        return None
    matches.sort(key=lambda candidate: len(_name_key(candidate.name)), reverse=True)
    best = matches[0]
    best_key = _name_key(best.name)
    if all(_name_key(other.name) in best_key for other in matches[1:]):
        return best
    return None


async def _resolve_product(db, hint: str):
    products = await products_repo.list_products(db, active_only=True)
    return _match_by_name(products, hint)


async def _resolve_client(db, hint: str):
    clients = await clients_repo.list_clients(db)
    return _match_by_name(clients, hint)


async def _resolve_client_exact(db, value: str):
    """Cliente cuyo nombre coincide exactamente con `value`, si es único."""
    key = _name_key(value)
    if not key:
        return None
    clients = await clients_repo.list_clients(db, search=value.strip())
    matches = [client for client in clients if _name_key(client.name) == key]
    return matches[0] if len(matches) == 1 else None


async def resolve_client_reference(db, args: dict) -> dict:
    """Resuelve `cliente_id` cuando llegó con un nombre en lugar de un id."""
    if db is None:
        return args
    value = args.get("cliente_id")
    if not value:
        return args
    if await _reference_exists(db, "cliente_id", str(value)):
        return args
    client = await _resolve_client_exact(db, str(value))
    if client is None:
        return args
    return {**args, "cliente_id": str(client.id)}


async def resolve_invalid_references(db, args: dict, hint: str) -> dict:
    """Corrige ids inexistentes usando el nombre de la entidad nombrado en el texto."""
    if db is None:
        return args
    resolved = dict(args)
    product_id = resolved.get("producto_id")
    if product_id and not await _reference_exists(db, "producto_id", str(product_id)):
        product = await _resolve_product(db, hint)
        if product is not None:
            resolved["producto_id"] = product.id
    client_id = resolved.get("cliente_id")
    if client_id and not await _reference_exists(db, "cliente_id", str(client_id)):
        client = await _resolve_client(db, hint) or await _resolve_client_exact(db, str(client_id))
        if client is not None:
            resolved["cliente_id"] = str(client.id)
    items = resolved.get("items")
    if isinstance(items, list):
        fixed_items = []
        for item in items:
            if isinstance(item, dict) and item.get("product_id"):
                if not await _reference_exists(db, "product_id", str(item["product_id"])):
                    product = await _resolve_product(db, hint)
                    if product is not None:
                        item = {**item, "product_id": product.id}
            fixed_items.append(item)
        resolved["items"] = fixed_items
    return resolved


async def resolve_entry_references(db, entry: dict, hint: str) -> dict:
    """Aplica la resolución por nombre a las referencias de una propuesta registrable."""
    if not entry.get("ok"):
        return entry
    arguments = entry.get("arguments") or {}
    herramienta = arguments.get("herramienta")
    argumentos = arguments.get("argumentos")
    if not herramienta or not isinstance(argumentos, dict):
        return entry
    resolved = await resolve_invalid_references(db, argumentos, hint)
    if resolved == argumentos:
        return entry
    return {**entry, "arguments": {**arguments, "argumentos": resolved}}


def _failure_key(entry: dict) -> str | None:
    if entry.get("ok"):
        return None
    arguments = entry.get("arguments") or {}
    herramienta = arguments.get("herramienta") or entry.get("name")
    argumentos = arguments.get("argumentos")
    if not isinstance(argumentos, dict):
        argumentos = arguments
    try:
        return f"{herramienta}:{json.dumps(argumentos, sort_keys=True, default=str)}"
    except (TypeError, ValueError):
        return None


PROPOSED_OK = (
    "Propuesta registrada. Respondé al usuario resumiendo la acción en una o dos frases "
    "(sin ids) y pidiéndole que confirme en la pantalla; todavía no se ejecutó nada."
)


def _summary_for(name: str, args: dict) -> str:
    if name == "crear_venta":
        items = [i for i in args.get("items", []) if isinstance(i, dict)]
        qty = sum(int(i.get("qty", 0) or 0) for i in items)
        resumen = f"Crear venta de {qty} unidades"
        if args.get("pago_porcentaje"):
            resumen += f" con seña del {args['pago_porcentaje']}%"
        elif args.get("pago_monto"):
            resumen += f" con seña de {args['pago_monto']} pesos"
        return resumen
    if name == "registrar_pago":
        prefijo = "Seña" if args.get("tipo") == "adelanto" else "Pago"
        return f"{prefijo} de {args.get('monto', '')} pesos".replace("  ", " ")
    if name == "cancelar_venta":
        return "Cancelar la venta"
    if name == "reponer_stock":
        acciones = []
        if args.get("cantidad"):
            acciones.append(f"sumar {args['cantidad']} unidades al stock")
        if args.get("precio_venta"):
            acciones.append(f"poner el precio de venta en {args['precio_venta']} pesos")
        return "Reponer stock: " + " y ".join(acciones) if acciones else "Reponer stock"
    return name


def _write_proposal(write_tools: list[BaseTool], call: dict) -> dict:
    """Convierte una llamada directa a una herramienta de escritura en una propuesta.

    La acción nunca se ejecuta: sólo queda registrada para que el usuario la confirme.
    """
    name = call["name"]
    args = call.get("args") or {}
    schema = next((tool_schema(t) for t in write_tools if t.name == name), {})
    problems = validate_args(name, schema, args)
    if problems:
        return {
            "name": name,
            "arguments": args,
            "result": (
                f"Argumentos inválidos para {name}: {'; '.join(problems)}. Mirá la firma "
                "exacta y volvé a llamar con los argumentos corregidos."
            ),
            "ok": False,
        }
    return {
        "name": "proponer_accion",
        "arguments": {"herramienta": name, "argumentos": args, "resumen": _summary_for(name, args)},
        "result": PROPOSED_OK,
        "ok": True,
    }


def _stringify(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)
