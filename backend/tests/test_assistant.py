import json

import pytest

from app.services.llm import assistant, guardrails


async def test_chat_stream_emits_events_and_persists_turn(auth_client, monkeypatch):
    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        assert emit is not None
        await emit("token", {"delta": "Tenés "})
        await emit("token", {"delta": "3 productos."})
        await emit("tool_start", {"name": "buscar_productos", "arguments": {"query": ""}})
        await emit("tool_end", {"name": "buscar_productos", "ok": True, "result": []})
        return "Tenés 3 productos.", [
            {"name": "buscar_productos", "arguments": {"query": ""}, "result": [], "ok": True}
        ]

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post(
        "/chat/stream", json={"thread_id": "hilo-sse", "message": "¿cuántos productos tengo?"}
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(resp.text)
    names = [event["event"] for event in events]
    assert names[0] == "start"
    assert names[-1] == "done"
    assert names == ["start", "token", "token", "tool_start", "tool_end", "done"]
    tokens = [event["data"]["delta"] for event in events if event["event"] == "token"]
    assert tokens == ["Tenés ", "3 productos."]
    done = events[-1]["data"]
    assert done["response"] == "Tenés 3 productos."
    assert done["thread_id"] == "hilo-sse"
    assert done["tool_calls"][0]["name"] == "buscar_productos"
    assert done["pending_action"] is None

    messages = await auth_client.get("/chat/threads/hilo-sse/messages")
    roles = [m["role"] for m in messages.json()]
    assert roles == ["user", "assistant"]
    assert messages.json()[-1]["content"] == "Tenés 3 productos."


async def test_chat_stream_emits_pending_action(auth_client, db, monkeypatch):
    from app.repositories import products as products_repo

    provider = await products_repo.create_provider(db, {"name": "Proveedor Stream", "active": True})
    product = await products_repo.create_product(
        db,
        {
            "name": "Manta Stream",
            "category": "mantas",
            "price": 1000,
            "cost": 500,
            "stock": 2,
            "min_stock": 1,
            "unit": "unidad",
            "provider_id": provider.id,
            "active": True,
        },
    )

    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        entry = {
            "name": "proponer_accion",
            "arguments": {
                "herramienta": "reponer_stock",
                "argumentos": {"producto_id": str(product.id), "cantidad": 10},
                "resumen": "Reponer stock: sumar 10 unidades al stock",
            },
            "result": "Propuesta registrada",
            "ok": True,
        }
        if emit:
            await emit("tool_start", {"name": "reponer_stock", "arguments": entry["arguments"]})
            await emit("tool_end", {"name": "reponer_stock", "ok": True, "result": "ok"})
        return "Puedo reponer el stock. ¿Confirmás?", [entry]

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post(
        "/chat/stream", json={"thread_id": "hilo-sse-pending", "message": "reponé 10 mantas"}
    )
    events = _parse_sse(resp.text)
    names = [event["event"] for event in events]
    assert names[-2:] == ["pending_action", "done"]
    pending = [event for event in events if event["event"] == "pending_action"][0]["data"]
    assert pending["tool"] == "reponer_stock"
    assert pending["summary"] == "Reponer stock: sumar 10 unidades al stock"
    done = events[-1]["data"]
    assert done["pending_action"]["token"] == pending["token"]

    unchanged = await products_repo.get_product(db, str(product.id))
    assert unchanged.stock == 2


async def test_chat_stream_emits_error_event_when_agent_fails(auth_client, monkeypatch):
    from app.core.errors import DependencyUnavailableError

    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        raise DependencyUnavailableError("El asistente no está disponible en este momento")

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post(
        "/chat/stream", json={"thread_id": "hilo-sse-error", "message": "hola"}
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    names = [event["event"] for event in events]
    assert names == ["start", "error"]
    assert "no está disponible" in events[-1]["data"]["detail"]

    messages = await auth_client.get("/chat/threads/hilo-sse-error/messages")
    assert [m["role"] for m in messages.json()] == ["user"]


class _ProviderError(Exception):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


async def test_chat_responde_503_generico_ante_falla_del_proveedor(auth_client, monkeypatch):
    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        raise _ProviderError("connection reset")

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post("/chat", json={"thread_id": "hilo-503", "message": "hola"})
    assert resp.status_code == 503
    assert resp.json()["detail"] == assistant.UNAVAILABLE_REPLY


async def test_chat_distingue_limite_del_proveedor(auth_client, monkeypatch):
    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        raise _ProviderError("rate limit reached for openai/gpt-oss-120b", status_code=429)

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post("/chat", json={"thread_id": "hilo-429", "message": "hola"})
    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert detail == assistant.RATE_LIMITED_REPLY
    assert "límite de uso" in detail


async def test_chat_stream_distingue_limite_del_proveedor(auth_client, monkeypatch):
    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        raise _ProviderError("rate limit reached", status_code=429)

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post(
        "/chat/stream", json={"thread_id": "hilo-429-sse", "message": "hola"}
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert events[-1]["event"] == "error"
    assert "límite de uso" in events[-1]["data"]["detail"]


def test_is_rate_limited_recorre_la_cadena_de_causas():
    from app.services.llm import assistant as assistant_module

    inner = _ProviderError("429", status_code=429)
    try:
        try:
            raise inner
        except Exception as exc:
            raise RuntimeError("falló el agente") from exc
    except RuntimeError as wrapped:
        assert assistant_module._is_rate_limited(wrapped) is True

    assert assistant_module._is_rate_limited(_ProviderError("timeout")) is False
    assert assistant_module._is_rate_limited(RuntimeError("boom")) is False


async def test_chat_stream_off_topic_has_no_tokens(auth_client):
    resp = await auth_client.post(
        "/chat/stream",
        json={"thread_id": "hilo-sse-off", "message": "¿quién ganó el mundial de fútbol?"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    names = [event["event"] for event in events]
    assert names == ["start", "done"]
    assert events[-1]["data"]["response"] == guardrails.OUT_OF_SCOPE_REPLY


async def test_chat_stream_matches_chat_contract(auth_client, monkeypatch):
    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        if emit:
            await emit("token", {"delta": "Mismo "})
            await emit("token", {"delta": "contenido"})
        return "Mismo contenido", []

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)
    streamed = await auth_client.post(
        "/chat/stream", json={"thread_id": "hilo-paridad-1", "message": "hola"}
    )
    done = _parse_sse(streamed.text)[-1]["data"]

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)
    posted = await auth_client.post(
        "/chat", json={"thread_id": "hilo-paridad-2", "message": "hola"}
    )
    comparable = {key: value for key, value in done.items() if key != "thread_id"}
    assert {key: value for key, value in posted.json().items() if key != "thread_id"} == comparable


def _parse_sse(text: str) -> list[dict]:
    events = []
    for frame in text.split("\n\n"):
        if not frame.strip():
            continue
        event, data = None, None
        for line in frame.split("\n"):
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        events.append({"event": event, "data": data})
    return events


def _fake_agent_env(monkeypatch, rounds: list[list], write_tools: list | None = None):
    """LLM falso que consume `rounds` de chunks AIMessageChunk y una tool de lectura."""
    from langchain_core.tools import tool

    from app.services.llm import agent

    @tool
    def buscar_productos(query: str) -> str:
        """Busca productos por nombre."""
        return "3 productos con stock"

    class FakeLLM:
        def __init__(self):
            self._rounds = list(rounds)
            self._i = 0
            self.ainvoke_calls = 0

        def bind_tools(self, tools):
            return self

        async def astream(self, messages):
            for chunk in self._rounds[self._i]:
                yield chunk
            self._i += 1

        async def ainvoke(self, messages):
            self.ainvoke_calls += 1
            raise AssertionError("run_agent debe usar astream, no ainvoke")

    fake = FakeLLM()

    async def fake_toolsets():
        return [buscar_productos, *(write_tools or [])], list(write_tools or [])

    monkeypatch.setattr(agent, "get_llm", lambda temperature=0: fake)
    monkeypatch.setattr(agent, "toolsets", fake_toolsets)
    return fake


def _tool_call_round():
    from langchain_core.messages import AIMessageChunk

    return [
        AIMessageChunk(
            content="",
            tool_call_chunks=[
                {
                    "name": "buscar_productos",
                    "args": '{"query": "alfombra"}',
                    "id": "call-1",
                    "index": 0,
                }
            ],
        )
    ]


def _text_round():
    from langchain_core.messages import AIMessageChunk

    return [AIMessageChunk(content="Tenés "), AIMessageChunk(content="3 productos con stock.")]


def _named_call_round(name: str, args: dict, call_id: str = "call-1"):
    import json as _json

    from langchain_core.messages import AIMessageChunk

    return [
        AIMessageChunk(
            content="",
            tool_call_chunks=[{"name": name, "args": _json.dumps(args), "id": call_id, "index": 0}],
        )
    ]


def _single_text_round(text: str):
    from langchain_core.messages import AIMessageChunk

    return [AIMessageChunk(content=text)]


async def test_run_agent_emits_token_and_tool_events(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(monkeypatch, [_tool_call_round(), _text_round()])
    events = []

    async def emit(event, payload):
        events.append((event, payload))

    reply, log = await agent.run_agent("cuántos productos tengo con stock?", emit=emit)

    assert [event for event, _ in events] == ["tool_start", "tool_end", "token", "token"]
    tool_start = events[0][1]
    assert tool_start["name"] == "buscar_productos"
    assert tool_start["arguments"] == {"query": "alfombra"}
    tool_end = events[1][1]
    assert tool_end["name"] == "buscar_productos"
    assert tool_end["ok"] is True
    assert tool_end["result"] == "3 productos con stock"
    tokens = [payload["delta"] for event, payload in events if event == "token"]
    assert tokens == ["Tenés ", "3 productos con stock."]
    assert reply == "Tenés 3 productos con stock."
    assert reply == "".join(tokens)
    assert log[0]["name"] == "buscar_productos"
    assert log[0]["ok"] is True


async def test_run_agent_without_emit_returns_identical_result(monkeypatch):
    from app.services.llm import agent

    message = "cuántos productos tengo con stock?"

    _fake_agent_env(monkeypatch, [_tool_call_round(), _text_round()])
    without = await agent.run_agent(message)

    _fake_agent_env(monkeypatch, [_tool_call_round(), _text_round()])
    events = []

    async def emit(event, payload):
        events.append((event, payload))

    with_events = await agent.run_agent(message, emit=emit)

    assert without == with_events
    assert events


async def test_run_agent_default_emit_is_noop(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(monkeypatch, [_text_round()])
    reply, log = await agent.run_agent("cuántos productos tengo?", emit=None)
    assert reply == "Tenés 3 productos con stock."
    assert log == []


async def test_run_agent_query_blocks_direct_write_call(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _named_call_round("crear_venta", {"cliente_id": "1", "items": [{"qty": 7}]}),
            _single_text_round("Camila Duarte no tiene órdenes pendientes."),
        ],
    )
    events = []

    async def emit(event, payload):
        events.append((event, payload))

    message = "quiero saber las ordenes de camila duarte y cuanta plata debe"
    reply, log = await agent.run_agent(message, emit=emit)

    assert log[0]["ok"] is False
    assert log[0]["result"] == agent.QUERY_NO_PROPOSAL
    assert reply == "Camila Duarte no tiene órdenes pendientes."
    assert not any(entry["ok"] for entry in log)
    tool_end = [payload for event, payload in events if event == "tool_end"][0]
    assert tool_end["ok"] is False
    assert "Confirmala en la pantalla" not in reply


async def test_run_agent_query_blocks_propose_tool_call(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _named_call_round(
                "proponer_accion",
                {
                    "herramienta": "crear_venta",
                    "argumentos": {"cliente_id": "1", "items": [{"qty": 7}]},
                    "resumen": "Venta",
                },
            ),
            _single_text_round("Las órdenes de Camila están al día."),
        ],
    )
    message = "buscá las ordenes de camila duarte y su saldo"
    reply, log = await agent.run_agent(message)

    assert log[0]["name"] == "proponer_accion"
    assert log[0]["ok"] is False
    assert log[0]["result"] == agent.QUERY_NO_PROPOSAL
    assert reply == "Las órdenes de Camila están al día."


async def test_run_agent_text_without_proposal_cannot_ask_confirmation(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _single_text_round("Confirma en la pantalla para ejecutar la búsqueda."),
            _single_text_round("Camila debe 53.200 en 1 orden."),
        ],
    )
    message = "cuánto debe camila duarte"
    reply, log = await agent.run_agent(message)

    assert reply == "Camila debe 53.200 en 1 orden."
    assert "pantalla" not in reply
    assert not agent._has_proposal(log)


async def test_run_agent_strips_confirmation_when_model_repeats(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _single_text_round("Camila debe 53.200. Confirma en la pantalla para ejecutar."),
            _single_text_round("Camila debe 53.200. Confirma en la pantalla para ejecutar."),
        ],
    )
    message = "cuánto debe camila duarte"
    reply, log = await agent.run_agent(message)

    assert reply == "Camila debe 53.200."
    assert "pantalla" not in reply
    assert not agent._has_proposal(log)


async def test_run_agent_strips_confirmation_without_screen_word(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _single_text_round(
                "Los clientes con pedido pendiente son 2. Confirma esta acción para continuar."
            ),
            _single_text_round(
                "Los clientes con pedido pendiente son 2. Confirma esta acción para continuar."
            ),
        ],
    )
    message = "cuáles son los clientes con pedidos pendientes de entrega y pago"
    reply, log = await agent.run_agent(message)

    assert reply == "Los clientes con pedido pendiente son 2."
    assert not agent._has_proposal(log)


async def test_run_agent_executes_json_tool_call_written_as_text(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _single_text_round(
                "Busco:\n```json\n"
                '{"name": "buscar_productos", "arguments": {"query": "alfombra"}}\n```\n'
                "Confirma esta acción para continuar."
            ),
            _single_text_round("Hay 3 productos con stock."),
        ],
    )
    message = "cuántos productos tengo con stock?"
    reply, log = await agent.run_agent(message)

    assert log[0]["name"] == "buscar_productos"
    assert log[0]["ok"] is True
    assert reply == "Hay 3 productos con stock."
    assert "Confirma" not in reply
    assert "```" not in reply
    assert not agent._has_proposal(log)


async def test_run_agent_write_message_still_proposes(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _named_call_round("crear_venta", {"cliente_id": "1", "items": [{"qty": 7}]}),
            _single_text_round(
                "Propuesta registrada: crear venta de 7 unidades. Confirmala en la pantalla."
            ),
        ],
        write_tools=[_stub_write_tool()],
    )
    message = "creá una venta de 7 soportes para marta"
    reply, log = await agent.run_agent(message)

    assert log[0]["name"] == "proponer_accion"
    assert log[0]["ok"] is True
    assert "Confirmala en la pantalla" in reply


async def test_run_agent_executes_read_tool_call_written_as_text(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _single_text_round('Listo, busco: buscar_productos(query="alfombra")'),
            _single_text_round("Tenés 3 productos con stock."),
        ],
    )
    events = []

    async def emit(event, payload):
        events.append((event, payload))

    reply, log = await agent.run_agent("buscá alfombras", emit=emit)

    assert log[0]["name"] == "buscar_productos"
    assert log[0]["arguments"] == {"query": "alfombra"}
    assert log[0]["ok"] is True
    assert reply == "Tenés 3 productos con stock."
    tool_events = [event for event, _ in events if event != "token"]
    assert tool_events == ["tool_start", "tool_end"]


async def test_run_agent_text_call_recovery_is_capped(monkeypatch):
    from app.services.llm import agent

    _fake_agent_env(
        monkeypatch,
        [
            _single_text_round('buscar_productos(query="alfombra")'),
            _single_text_round('buscar_productos(query="alfombra")'),
            _single_text_round('buscar_productos(query="alfombra")'),
            _single_text_round("No encontré resultados."),
        ],
    )
    reply, log = await agent.run_agent("buscá alfombras")

    assert len(log) == agent.MAX_TEXT_RECOVERIES
    assert reply == "No encontré resultados."


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Vamos a reponer 68 unidades del tapiz. ¿Confirmás esta acción?", True),
        ("Confirmá en la pantalla", True),
        ("¿Me confirmás?", True),
        ("confirmalo cuando quieras", True),
        ("Confirma en la pantalla para ejecutar.", True),
        ("No hay nada que confirmar.", False),
        ("El pedido quedó confirmado.", False),
        ("Camila debe 53200 pesos.", False),
    ],
)
def test_asks_confirmation_detects_voseo_and_forms(text: str, expected: bool):
    from app.services.llm import agent

    assert agent._asks_confirmation(text) is expected


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "Reponer stock: sumar 68 unidades al stock del tapiz. "
            "Hecho. Revisá el resultado en la pantalla.",
            True,
        ),
        ("Listo, quedó hecho.", True),
        ("La venta ya fue ejecutada.", True),
        ("Se actualizó el precio del producto.", True),
        ("Reponer stock: sumar 68 unidades al stock del tapiz.", False),
        ("Confirmala en la pantalla.", False),
        ("¿Cuántos productos tengo con stock?", False),
    ],
)
def test_claims_execution_detects_success_phrases(text: str, expected: bool):
    from app.services.llm import agent

    assert agent._claims_execution(text) is expected


async def test_run_agent_does_not_return_hallucinated_success(monkeypatch):
    from app.services.llm import agent

    hallucination = (
        "Vamos a reponer 68 unidades del tapiz mural Sol y mantener su precio actual. "
        "¿Confirmás esta acción?\n\n"
        "Reponer stock: sumar 68 unidades al stock del tapiz mural Sol. "
        "Hecho. Revisá el resultado en la pantalla."
    )
    _fake_agent_env(monkeypatch, [_single_text_round(hallucination)] * 3)

    reply, log = await agent.run_agent(
        "repone tapiz mural sol por 68 unidades manteniendo el precio"
    )

    assert "Hecho" not in reply
    assert "Revisá el resultado" not in reply
    assert not agent._has_proposal(log)


async def test_run_agent_hallucinated_text_recovers_into_a_proposal(monkeypatch):
    from app.services.llm import agent, assistant

    hallucination = (
        "Vamos a reponer 68 unidades del tapiz mural Sol y mantener su precio actual. "
        "¿Confirmás esta acción?\n\n"
        "Reponer stock: sumar 68 unidades al stock del tapiz mural Sol. "
        "Hecho. Revisá el resultado en la pantalla."
    )
    _fake_agent_env(
        monkeypatch,
        [
            _single_text_round(hallucination),
            _named_call_round("reponer_stock", {"producto_id": "abc123", "cantidad": 68}),
            _single_text_round(
                "Reponer stock: sumar 68 unidades al stock del tapiz mural Sol. "
                "Confirmala en la pantalla."
            ),
        ],
        write_tools=[_stub_reponer_tool()],
    )

    reply, log = await agent.run_agent(
        "repone tapiz mural sol por 68 unidades manteniendo el precio"
    )

    assert agent._has_proposal(log)
    pending = assistant._pending_from(log, user_id="u-hallu", thread_id="t-hallu")
    assert pending is not None
    assert pending["tool"] == "reponer_stock"
    assert pending["args"] == {"producto_id": "abc123", "cantidad": 68}
    assert "Confirmala en la pantalla" in reply


def test_strip_text_calls_removes_call_block():
    from app.services.llm import agent

    text = (
        "Encontré el tapiz. Vamos a reponer.\n\n"
        'proponer_accion(\n    herramienta="reponer_stock",\n'
        '    argumentos={"producto_id": "idfalso", "cantidad": 68},\n'
        '    resumen="Reponer 68 unidades."\n)\n'
    )
    cleaned = agent._strip_text_calls(text, agent.WRITE_TOOLS | {"proponer_accion"})

    assert "proponer_accion(" not in cleaned
    assert "Encontré el tapiz. Vamos a reponer." in cleaned


async def test_run_agent_retries_text_call_with_bad_reference(monkeypatch):
    from app.services.llm import agent

    bad = (
        "Encontré el tapiz. Vamos a reponer.\n\n"
        'proponer_accion(\n    herramienta="reponer_stock",\n'
        '    argumentos={"producto_id": "idfalso", "cantidad": 68},\n'
        '    resumen="Reponer 68 unidades."\n)'
    )
    good = (
        "Encontré el tapiz. Vamos a reponer.\n\n"
        'proponer_accion(\n    herramienta="reponer_stock",\n'
        '    argumentos={"producto_id": "abc123", "cantidad": 68},\n'
        '    resumen="Reponer 68 unidades."\n)'
    )
    _fake_agent_env(
        monkeypatch,
        [_single_text_round(bad), _single_text_round(good)],
        write_tools=[_stub_reponer_tool()],
    )

    async def fake_feedback(db, name, args):
        if args.get("producto_id") == "abc123":
            return None
        return "Referencias inválidas: no existe el producto con id 'idfalso'."

    monkeypatch.setattr(agent, "reference_feedback", fake_feedback)

    reply, log = await agent.run_agent(
        "repone tapiz mural sol por 68 unidades manteniendo el precio"
    )

    assert agent._has_proposal(log)
    assert "proponer_accion(" not in reply


async def test_run_agent_never_returns_raw_text_call(monkeypatch):
    from app.services.llm import agent

    bad = (
        "Encontré el tapiz. Vamos a reponer.\n\n"
        'proponer_accion(\n    herramienta="reponer_stock",\n'
        '    argumentos={"producto_id": "idfalso", "cantidad": 68},\n'
        '    resumen="Reponer 68 unidades."\n)'
    )
    _fake_agent_env(
        monkeypatch,
        [_single_text_round(bad)] * agent.MAX_STEPS,
        write_tools=[_stub_reponer_tool()],
    )

    async def fake_feedback(db, name, args):
        return "Referencias inválidas: no existe el producto con id 'idfalso'."

    monkeypatch.setattr(agent, "reference_feedback", fake_feedback)

    reply, log = await agent.run_agent(
        "repone tapiz mural sol por 68 unidades manteniendo el precio"
    )

    assert "proponer_accion(" not in reply
    assert not agent._has_proposal(log)
    assert "Hecho" not in reply


def test_match_by_name_picks_the_product_named_in_the_text():
    from types import SimpleNamespace

    from app.services.llm import agent

    products = [
        SimpleNamespace(id="p-sol", name="Tapiz mural Sol"),
        SimpleNamespace(id="p-luna", name="Tapiz mural Luna"),
    ]
    match = agent._match_by_name(products, "repone tapiz mural sol por 68 unidades")

    assert match is not None
    assert match.id == "p-sol"


def test_match_by_name_ignores_ambiguous_text():
    from types import SimpleNamespace

    from app.services.llm import agent

    products = [
        SimpleNamespace(id="p-sol", name="Tapiz mural Sol"),
        SimpleNamespace(id="p-luna", name="Tapiz mural Luna"),
    ]
    match = agent._match_by_name(
        products, "reponé tapiz mural sol y tapiz mural luna por 10 unidades"
    )

    assert match is None


async def test_run_agent_resolves_hallucinated_product_id_by_name(monkeypatch):
    from types import SimpleNamespace

    from app.services.llm import agent

    product = SimpleNamespace(id="6aca6dc2bd6d325d5f281657", name="Tapiz mural Sol")
    bad = (
        "Encontré el tapiz. Vamos a reponer.\n\n"
        'proponer_accion(\n    herramienta="reponer_stock",\n'
        '    argumentos={"producto_id": "6aca6dc4bd6d325d5f28165e", "cantidad": 68},\n'
        '    resumen="Reponer 68 unidades del tapiz mural Sol."\n)'
    )
    _fake_agent_env(monkeypatch, [_single_text_round(bad)], write_tools=[_stub_reponer_tool()])

    async def fake_exists(db, field, value):
        return value == product.id

    async def fake_list(db, **kwargs):
        return [product]

    monkeypatch.setattr(agent, "_reference_exists", fake_exists)
    monkeypatch.setattr(agent.products_repo, "list_products", fake_list)

    reply, log = await agent.run_agent(
        "repone tapiz mural sol por 68 unidades manteniendo el precio", db=object()
    )

    assert agent._has_proposal(log)
    assert log[-1]["arguments"]["argumentos"]["producto_id"] == product.id
    assert "Propuesta registrada" in reply


async def test_run_agent_stops_after_repeated_identical_failures(monkeypatch):
    from app.services.llm import agent

    bad = (
        "Encontré el tapiz. Vamos a reponer.\n\n"
        'proponer_accion(\n    herramienta="reponer_stock",\n'
        '    argumentos={"producto_id": "idfalso", "cantidad": 68},\n'
        '    resumen="Reponer 68 unidades."\n)'
    )
    fake = _fake_agent_env(
        monkeypatch,
        [_single_text_round(bad)] * agent.MAX_STEPS,
        write_tools=[_stub_reponer_tool()],
    )

    async def fake_feedback(db, name, args):
        return "Referencias inválidas: no existe el producto con id 'idfalso'."

    monkeypatch.setattr(agent, "reference_feedback", fake_feedback)

    reply, log = await agent.run_agent(
        "repone tapiz mural sol por 68 unidades manteniendo el precio"
    )

    assert fake._i <= agent.MAX_IDENTICAL_FAILURES
    assert reply == agent.UNRESOLVED_REFERENCE_REPLY
    assert not agent._has_proposal(log)


def test_result_ok_flags_mcp_validation_errors():
    from app.services.llm import agent

    validation = [
        {
            "type": "text",
            "text": "2 validation errors for call[listar_ventas]\nestado\n"
            "  Input should be a valid string",
        }
    ]
    assert agent._result_ok("listar_ventas", validation) is False
    assert agent._result_ok("listar_ventas", [{"type": "text", "text": "[]"}]) is True


async def test_chat_blocks_off_topic(auth_client):
    resp = await auth_client.post(
        "/chat", json={"thread_id": "hilo-1", "message": "¿quién ganó el mundial de fútbol?"}
    )
    assert resp.status_code == 200
    assert resp.json()["response"] == guardrails.OUT_OF_SCOPE_REPLY
    assert resp.json()["tool_calls"] == []

    messages = await auth_client.get("/chat/threads/hilo-1/messages")
    roles = [m["role"] for m in messages.json()]
    assert roles == ["user", "assistant"]


async def test_chat_uses_agent_and_persists_tool_calls(auth_client, monkeypatch):
    async def fake_run_agent(message, history=None, *, db=None):
        return "Tenés 3 productos con stock.", [
            {"name": "buscar_productos", "arguments": {"query": ""}, "result": [], "ok": True}
        ]

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post(
        "/chat", json={"thread_id": "hilo-2", "message": "¿cuántos productos tengo con stock?"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["response"] == "Tenés 3 productos con stock."
    assert body["tool_calls"][0]["name"] == "buscar_productos"

    messages = await auth_client.get("/chat/threads/hilo-2/messages")
    assistant_msg = messages.json()[-1]
    assert assistant_msg["role"] == "assistant"
    assert assistant_msg["tool_calls"][0]["name"] == "buscar_productos"


async def test_chat_redacts_ids_in_unsafe_answer(auth_client, monkeypatch):
    async def fake_run_agent(message, history=None, *, db=None):
        return "El id es 507f1f77bcf86cd799439011", []

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post(
        "/chat", json={"thread_id": "hilo-3", "message": "dame el id del producto"}
    )
    assert resp.status_code == 200
    assert resp.json()["response"] == "El id es un id interno"


async def test_chat_redacta_pii_antes_de_llamar_al_modelo(auth_client, monkeypatch):
    captured = {}

    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        captured["message"] = message
        return "Listo.", []

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)
    monkeypatch.setattr(assistant.guardrails, "is_off_topic", lambda text: False)

    resp = await auth_client.post(
        "/chat",
        json={
            "thread_id": "hilo-pii",
            "message": "mi telefono es 1165245400 y el mail es juan.perez@gmail.com",
        },
    )
    assert resp.status_code == 200
    sent = captured["message"]
    assert "1165245400" not in sent
    assert "juan.perez@gmail.com" not in sent
    assert guardrails.REDACTED_PLACEHOLDER in sent

    messages = await auth_client.get("/chat/threads/hilo-pii/messages")
    stored = messages.json()[0]
    assert stored["role"] == "user"
    assert stored["content"] == sent


async def test_chat_stream_redacta_pii_antes_de_llamar_al_modelo(auth_client, monkeypatch):
    captured = {}

    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        captured["message"] = message
        return "Listo.", []

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)
    monkeypatch.setattr(assistant.guardrails, "is_off_topic", lambda text: False)

    resp = await auth_client.post(
        "/chat/stream",
        json={"thread_id": "hilo-pii-stream", "message": "mi instagram es @casaestilo"},
    )
    assert resp.status_code == 200
    assert "@casaestilo" not in captured["message"]
    assert guardrails.REDACTED_PLACEHOLDER in captured["message"]

    messages = await auth_client.get("/chat/threads/hilo-pii-stream/messages")
    assert "@casaestilo" not in messages.json()[0]["content"]


async def test_chat_reenvia_historial_enmascarado(auth_client, db, user, monkeypatch):
    from app.services import chat_history

    await chat_history.create_thread(db, str(user.id), "hilo-pii-viejo")
    await chat_history.append_message(
        db, "hilo-pii-viejo", "user", "mi telefono es 1165245400 y vivo en Calle 123"
    )
    await chat_history.append_message(db, "hilo-pii-viejo", "assistant", "Anotado.")

    captured = {}

    async def fake_run_agent(message, history=None, *, db=None, emit=None):
        captured["history"] = list(history or [])
        return "Listo.", []

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post(
        "/chat", json={"thread_id": "hilo-pii-viejo", "message": "¿cuánto stock hay?"}
    )
    assert resp.status_code == 200
    joined = " ".join(content for _, content in captured["history"])
    assert "1165245400" not in joined
    assert guardrails.REDACTED_PLACEHOLDER in joined


async def test_chat_write_requires_ui_confirmation(auth_client, db, monkeypatch):
    from app.repositories import products as products_repo

    provider = await products_repo.create_provider(
        db, {"name": "Proveedor Confirm", "active": True}
    )
    product = await products_repo.create_product(
        db,
        {
            "name": "Manta Confirmada",
            "category": "mantas",
            "price": 1000,
            "cost": 500,
            "stock": 2,
            "min_stock": 1,
            "unit": "unidad",
            "provider_id": provider.id,
            "active": True,
        },
    )

    async def fake_run_agent(message, history=None, *, db=None):
        return (
            "Puedo reponer el stock. ¿Confirmás?",
            [
                {
                    "name": "proponer_accion",
                    "arguments": {
                        "herramienta": "reponer_stock",
                        "argumentos": {"producto_id": str(product.id), "cantidad": 10},
                        "resumen": "Reponer stock: sumar 10 unidades al stock",
                    },
                    "result": "Propuesta registrada",
                    "ok": True,
                }
            ],
        )

    monkeypatch.setattr(assistant.agent, "run_agent", fake_run_agent)

    resp = await auth_client.post(
        "/chat", json={"thread_id": "hilo-4", "message": "reponé 10 mantas"}
    )
    assert resp.status_code == 200
    pending = resp.json()["pending_action"]
    assert pending["tool"] == "reponer_stock"
    assert pending["summary"] == "Reponer stock: sumar 10 unidades al stock"

    unchanged = await products_repo.get_product(db, str(product.id))
    assert unchanged.stock == 2

    confirmed = await auth_client.post(
        "/chat/confirm", json={"thread_id": "hilo-4", "token": pending["token"]}
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["pending_action"] is None

    import re

    confirmation = confirmed.json()["response"]
    assert confirmation.startswith("Listo, quedó hecho: Reponer stock: sumar 10 unidades al stock.")
    assert re.search(r"\b[0-9a-f]{24}\b", confirmation) is None

    updated = await products_repo.get_product(db, str(product.id))
    assert updated.stock == 12


async def test_chat_confirm_resuelve_cliente_por_nombre(auth_client, db, user):
    from app.repositories import clients as clients_repo
    from app.repositories import products as products_repo
    from app.repositories import sales as sales_repo
    from app.services import pending_actions

    provider = await products_repo.create_provider(db, {"name": "Proveedor Nombre", "active": True})
    product = await products_repo.create_product(
        db,
        {
            "name": "Tapiz Nombre",
            "category": "tapices",
            "price": 1000,
            "cost": 500,
            "stock": 10,
            "min_stock": 1,
            "unit": "unidad",
            "provider_id": provider.id,
            "active": True,
        },
    )
    client = await clients_repo.create_client(
        db, {"name": "Camila Duarte", "type": "minorista", "active": True}
    )

    entry = pending_actions.create(
        user_id=str(user.id),
        thread_id="hilo-confirm-nombre",
        tool="crear_venta",
        args={
            "cliente_id": "Camila Duarte",
            "items": [{"product_id": str(product.id), "qty": 2}],
        },
        summary="Crear venta de 2 unidades",
    )
    resp = await auth_client.post(
        "/chat/confirm", json={"thread_id": "hilo-confirm-nombre", "token": entry["token"]}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["pending_action"] is None
    assert body["tool_calls"][0]["arguments"]["cliente_id"] == str(client.id)

    sales = await sales_repo.list_sales(db, client_id=str(client.id))
    assert len(sales) == 1
    assert sales[0].total == 2000


async def test_chat_confirm_no_adivina_cliente_ambiguo(auth_client, db, user):
    from app.repositories import clients as clients_repo
    from app.services import pending_actions

    for name in ("Marta Gómez", "Marta Pérez"):
        await clients_repo.create_client(db, {"name": name, "type": "minorista", "active": True})

    entry = pending_actions.create(
        user_id=str(user.id),
        thread_id="hilo-confirm-ambiguo",
        tool="crear_venta",
        args={
            "cliente_id": "Marta",
            "items": [{"description": "Tapiz", "qty": 1, "unit_price": 1000}],
        },
        summary="Crear venta de 1 unidad",
    )
    resp = await auth_client.post(
        "/chat/confirm", json={"thread_id": "hilo-confirm-ambiguo", "token": entry["token"]}
    )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert "más de un cliente" in detail
    assert "nombre completo" in detail


async def test_chat_confirm_rechaza_cliente_inexistente(auth_client, db, user):
    from app.services import pending_actions

    entry = pending_actions.create(
        user_id=str(user.id),
        thread_id="hilo-confirm-fantasma",
        tool="crear_venta",
        args={
            "cliente_id": "Cliente Fantasma",
            "items": [{"description": "Tapiz", "qty": 1, "unit_price": 1000}],
        },
        summary="Crear venta de 1 unidad",
    )
    resp = await auth_client.post(
        "/chat/confirm", json={"thread_id": "hilo-confirm-fantasma", "token": entry["token"]}
    )
    assert resp.status_code == 422
    assert "no existe el cliente" in resp.json()["detail"]


async def test_chat_confirm_rejects_unknown_token(auth_client):
    resp = await auth_client.post(
        "/chat/confirm", json={"thread_id": "hilo-5", "token": "no-existe"}
    )
    assert resp.status_code == 404


def test_unwrap_result_decodes_mcp_content_blocks():
    from app.services.llm import assistant

    raw = [{"type": "text", "text": '{"nombre": "Nora"}'}]
    assert assistant._unwrap_result(raw) == {"nombre": "Nora"}
    assert assistant._unwrap_result({"id": "1"}) == {"id": "1"}


def _stub_write_tool(name="crear_venta", schema=None):
    from types import SimpleNamespace

    return SimpleNamespace(
        name=name,
        description="Registra una venta.",
        args_schema=schema
        or {
            "type": "object",
            "properties": {
                "cliente_id": {"type": "string"},
                "items": {"type": "array"},
                "pago_porcentaje": {
                    "type": "number",
                    "default": 0,
                    "minimum": 0,
                    "maximum": 100,
                },
                "pago_tipo": {
                    "type": "string",
                    "enum": ["adelanto", "pago"],
                    "default": "adelanto",
                },
            },
            "required": ["cliente_id", "items"],
        },
    )


def _stub_reponer_tool():
    return _stub_write_tool(
        name="reponer_stock",
        schema={
            "type": "object",
            "properties": {
                "producto_id": {"type": "string"},
                "cantidad": {"type": "integer"},
                "precio_venta": {"type": "integer", "default": 0},
            },
            "required": ["producto_id", "cantidad"],
        },
    )


def test_signatures_text_shows_exact_arguments():
    from app.services.llm import agent

    text = agent.signatures_text([_stub_write_tool()])
    assert "crear_venta(" in text
    assert "cliente_id: (texto)!" in text
    assert "pago_tipo: (adelanto | pago)" in text
    assert "pago_porcentaje: (número) = 0" in text
    assert agent.signatures_text([]) == ""


def test_propose_tool_rejects_arguments_that_do_not_match_the_signature():
    from app.services.llm import agent

    propose = agent._propose_tool([_stub_write_tool()])

    valid = propose.invoke(
        {
            "herramienta": "crear_venta",
            "argumentos": {"cliente_id": "1", "items": [{"qty": 7}]},
            "resumen": "Venta",
        }
    )
    assert "registrada" in valid.lower()

    invalid = propose.invoke(
        {
            "herramienta": "crear_venta",
            "argumentos": {"cliente": {"nombre": "Marta"}, "estado": "pendiente"},
            "resumen": "Venta",
        }
    )
    assert "Argumentos inválidos para crear_venta" in invalid
    assert "falta 'cliente_id' (obligatorio)" in invalid
    assert "falta 'items' (obligatorio)" in invalid
    assert "'cliente' no es un parámetro de crear_venta" in invalid

    unknown_tool = propose.invoke({"herramienta": "borrar_todo", "argumentos": {}, "resumen": "x"})
    assert "no es una acción válida" in unknown_tool

    bad_enum = propose.invoke(
        {
            "herramienta": "crear_venta",
            "argumentos": {
                "cliente_id": "1",
                "items": [],
                "pago_tipo": "seña",
                "pago_porcentaje": 150,
            },
            "resumen": "x",
        }
    )
    assert "'pago_tipo' debe ser uno de: adelanto, pago" in bad_enum
    assert "'pago_porcentaje' debe ser menor o igual a 100" in bad_enum


def test_write_call_is_converted_to_a_proposal_and_never_executed():
    from app.services.llm import agent

    write_tools = [_stub_write_tool()]

    entry = agent._write_proposal(
        write_tools,
        {
            "name": "crear_venta",
            "args": {
                "cliente_id": "1",
                "items": [{"qty": 7}],
                "pago_porcentaje": 50,
            },
        },
    )
    assert entry["name"] == "proponer_accion"
    assert entry["arguments"]["herramienta"] == "crear_venta"
    assert entry["arguments"]["argumentos"]["cliente_id"] == "1"
    assert "seña del 50%" in entry["arguments"]["resumen"]
    assert entry["ok"] is True
    assert "propuesta registrada" in entry["result"].lower()

    invalid = agent._write_proposal(write_tools, {"name": "crear_venta", "args": {"cliente": {}}})
    assert invalid["name"] == "crear_venta"
    assert invalid["ok"] is False
    assert invalid["result"].startswith("Argumentos inválidos para crear_venta")
    assert "falta 'cliente_id' (obligatorio)" in invalid["result"]

    assert agent._result_ok("proponer_accion", "Propuesta registrada.")
    assert not agent._result_ok("proponer_accion", "Argumentos inválidos para crear_venta.")
    assert agent._result_ok("buscar_productos", [])
    assert not agent._result_ok("buscar_productos", {"error": "boom"})


def test_write_call_written_as_text_becomes_a_proposal():
    from app.services.llm import agent

    write_tools = [_stub_write_tool()]
    text = (
        "Te propongo esto:\n```json\n"
        'crear_venta(cliente_id="507f1f77bcf86cd799439011", '
        'items=[{"product_id": "507f1f77bcf86cd799439012", "qty": 7}], '
        "pago_porcentaje=50)\n```"
    )
    entry = agent._text_call_entry(text, write_tools)
    assert entry is not None
    assert entry["name"] == "proponer_accion"
    assert entry["arguments"]["herramienta"] == "crear_venta"
    assert entry["arguments"]["argumentos"]["cliente_id"] == "507f1f77bcf86cd799439011"
    assert entry["ok"] is True
    assert "7 unidades" in entry["arguments"]["resumen"]

    reply = agent._proposal_reply(entry)
    assert reply.startswith("Propuesta registrada:")
    assert "507f1f77bcf86cd799439011" not in reply


def test_propose_call_written_as_text_becomes_a_proposal():
    from app.services.llm import agent

    write_tools = [_stub_write_tool()]
    text = (
        "```json\n"
        'proponer_accion(herramienta="crear_venta", '
        'argumentos={"cliente_id": "507f1f77bcf86cd799439011", "items": []}, '
        'resumen="Venta para Marta")\n```'
    )
    entry = agent._text_call_entry(text, write_tools)
    assert entry is not None
    assert entry["ok"] is True
    assert entry["arguments"]["resumen"] == "Venta para Marta"

    invalid = agent._text_call_entry("crear_venta(items=[])", write_tools)
    assert invalid is not None
    assert invalid["ok"] is False
    assert "falta 'cliente_id'" in invalid["result"]

    assert agent._text_call_entry("¿Cuánto stock hay en el depósito?", write_tools) is None


def test_json_object_call_written_as_text_is_detected():
    from app.services.llm import agent

    read_text = (
        "Listo, verifico:\n```json\n"
        '{"name": "listar_ventas", "arguments": {"estado": "pendiente", "limite": 20}}\n```'
    )
    assert agent._extract_text_call(read_text, {"listar_ventas"}) == (
        "listar_ventas",
        {"estado": "pendiente", "limite": 20},
    )
    assert agent._extract_text_call(read_text, {"buscar_productos"}) is None

    write_text = '{"arguments": {"cliente_id": "1", "items": [{"qty": 7}]}, "name": "crear_venta"}'
    entry = agent._text_call_entry(write_text, [_stub_write_tool()])
    assert entry is not None
    assert entry["name"] == "proponer_accion"
    assert entry["ok"] is True
    assert entry["arguments"]["herramienta"] == "crear_venta"


async def test_check_references_rejects_invented_ids(db):
    from app.services.llm import agent

    problems = await agent.check_references(
        db, "reponer_stock", {"producto_id": "persa_roja", "cantidad": 10}
    )
    assert problems
    assert "no existe el producto" in problems[0]

    problems = await agent.check_references(
        db,
        "crear_venta",
        {"cliente_id": "no-existe", "items": [{"description": "x", "qty": 2}]},
    )
    assert any("cliente" in problem for problem in problems)

    assert await agent.check_references(None, "crear_venta", {"cliente_id": "x"}) == []


async def test_reference_feedback_suggests_real_ids(db):
    from bson import ObjectId

    from app.repositories import products as products_repo
    from app.services.llm import agent

    provider = await products_repo.create_provider(db, {"name": "Proveedor IA", "active": True})
    product = await products_repo.create_product(
        db,
        {
            "name": "Alfombra persa roja",
            "category": "alfombras",
            "price": 45000,
            "cost": 20000,
            "stock": 7,
            "min_stock": 2,
            "unit": "unidad",
            "provider_id": ObjectId(str(provider.id)),
            "active": True,
        },
    )

    feedback = await agent.reference_feedback(
        db, "reponer_stock", {"producto_id": "alfombra-persa-roja", "cantidad": 10}
    )
    assert feedback is not None
    assert "no existe el producto" in feedback
    assert product.name in feedback
    assert str(product.id) in feedback

    ok = await agent.reference_feedback(
        db, "reponer_stock", {"producto_id": str(product.id), "cantidad": 10}
    )
    assert ok is None


def test_has_proposal_detects_registered_proposal_only():
    from app.services.llm import agent

    log = [
        {"name": "listar_ventas", "arguments": {}, "result": [], "ok": True},
        {"name": "crear_venta", "arguments": {}, "result": "Argumentos inválidos", "ok": False},
    ]
    assert agent._has_proposal(log) is False
    log.append(
        {"name": "proponer_accion", "arguments": {}, "result": "Propuesta registrada", "ok": True}
    )
    assert agent._has_proposal(log) is True


def test_summary_for_hides_ids_and_uses_spanish():
    from app.services.llm import agent

    assert agent._summary_for("cancelar_venta", {}) == "Cancelar la venta"
    assert (
        agent._summary_for("registrar_pago", {"monto": 3750, "tipo": "adelanto"})
        == "Seña de 3750 pesos"
    )
    venta = agent._summary_for(
        "crear_venta",
        {
            "items": [{"qty": 7}],
            "pago_porcentaje": 50,
        },
    )
    assert venta == "Crear venta de 7 unidades con seña del 50%"
    assert (
        agent._summary_for("reponer_stock", {"cantidad": 10, "precio_venta": 35000})
        == "Reponer stock: sumar 10 unidades al stock y poner el precio de venta en 35000 pesos"
    )


def test_validate_args_reports_types():
    from app.services.llm import agent

    schema = {
        "type": "object",
        "properties": {"monto": {"type": "integer"}},
        "required": ["monto"],
    }
    assert agent.validate_args("registrar_pago", schema, {"monto": "mil"}) == [
        "'monto' debe ser número entero"
    ]
    assert agent.validate_args("registrar_pago", schema, {"monto": 500}) == []
    assert agent.validate_args("registrar_pago", {}, {"monto": 500}) == []


def test_pending_from_skips_rejected_proposal():
    from app.services.llm import assistant

    calls = [
        {
            "name": "proponer_accion",
            "arguments": {
                "herramienta": "crear_venta",
                "argumentos": {"cliente": {}},
                "resumen": "Mala",
            },
            "result": "Argumentos inválidos para crear_venta: falta 'cliente_id' (obligatorio).",
            "ok": True,
        },
        {
            "name": "proponer_accion",
            "arguments": {
                "herramienta": "crear_venta",
                "argumentos": {"cliente_id": "1", "items": [{"qty": 7}]},
                "resumen": "Venta de 7 soportes",
            },
            "result": "Propuesta registrada.",
            "ok": True,
        },
    ]
    pending = assistant._pending_from(calls, user_id="u-rechazo", thread_id="t-rechazo")
    assert pending is not None
    assert pending["summary"] == "Venta de 7 soportes"
    assert pending["args"] == {"cliente_id": "1", "items": [{"qty": 7}]}

    only_rejected = assistant._pending_from(calls[:1], user_id="u-2", thread_id="t-2")
    assert only_rejected is None


def test_summarize_validation_extracts_spanish_problems():
    from app.services.llm import assistant

    text = (
        "7 validation errors for call[crear_venta]\n"
        "cliente_id\n"
        "  Missing required argument [type=missing_argument, input_value={}, input_type=dict]\n"
        "  For further information visit https://errors.pydantic.dev/2.13/\n"
        "cliente\n"
        "  Unexpected keyword argument [type=unexpected_keyword_argument, input_value={}, "
        "input_type=dict]\n"
    )
    summary = assistant._summarize_validation(text)
    assert summary.startswith("crear_venta:")
    assert "falta 'cliente_id' (obligatorio)" in summary
    assert "'cliente' no es un parámetro de crear_venta" in summary

    failure = assistant._result_failure({"texto": text})
    assert failure is not None and "crear_venta" in failure
    assert assistant._result_failure({"texto": "todo bien"}) is None
    assert assistant._result_failure({"error": "La venta no existe"}) == "La venta no existe"


async def test_chat_confirm_rejects_invalid_arguments(auth_client, user):
    from app.services import pending_actions

    entry = pending_actions.create(
        user_id=str(user.id),
        thread_id="hilo-args-invalidos",
        tool="crear_venta",
        args={"cliente": {}, "estado": "pendiente"},
        summary="Venta inválida",
    )
    resp = await auth_client.post(
        "/chat/confirm", json={"thread_id": "hilo-args-invalidos", "token": entry["token"]}
    )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert "falta 'cliente_id' (obligatorio)" in detail
    assert "'cliente' no es un parámetro de crear_venta" in detail


def test_write_tools_never_reach_the_agent():
    from app.services.llm import agent

    propose = agent._propose_tool([_stub_reponer_tool()])
    assert propose.name == "proponer_accion"
    assert agent.WRITE_TOOLS == {
        "crear_venta",
        "registrar_pago",
        "cancelar_venta",
        "reponer_stock",
    }
    result = propose.invoke(
        {
            "herramienta": "reponer_stock",
            "argumentos": {"producto_id": "1", "cantidad": 10},
            "resumen": "Reponer stock",
        }
    )
    assert "registrada" in result.lower()

    read_only = propose.invoke({"herramienta": "listar_ventas", "argumentos": {}, "resumen": "x"})
    assert "no es una acción válida" in read_only


def test_pending_action_accepts_dict_or_json_string():
    from app.services.llm import assistant

    calls = [
        {
            "name": "proponer_accion",
            "arguments": {
                "herramienta": "reponer_stock",
                "argumentos": '{"producto_id": "1", "cantidad": 10}',
                "resumen": "Reponer stock",
            },
        }
    ]
    pending = assistant._pending_from(calls, user_id="u-normalize", thread_id="t-normalize")
    assert pending is not None
    assert pending["args"] == {"producto_id": "1", "cantidad": 10}

    calls[0]["arguments"]["argumentos"] = {"producto_id": "2", "cantidad": 20}
    pending = assistant._pending_from(calls, user_id="u-normalize-2", thread_id="t-normalize-2")
    assert pending is not None
    assert pending["args"] == {"producto_id": "2", "cantidad": 20}
