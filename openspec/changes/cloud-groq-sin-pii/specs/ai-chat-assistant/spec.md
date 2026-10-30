# Spec Delta

## MODIFIED Requirements

### Requirement: El asistente usa un proveedor de LLM configurable

El asistente SHALL obtener su modelo de chat de una fábrica única seleccionable por la variable de entorno `LLM_PROVIDER`: `ollama` (modelo local, por defecto) o `groq` (`openai/gpt-oss-120b` servido por Groq). Los embeddings y la base vectorial SHALL seguir siendo locales en ambos modos.

#### Scenario: Modo local

- **WHEN** `LLM_PROVIDER=ollama`
- **THEN** las respuestas las genera el modelo local servido por Ollama y no se usa ningún proveedor cloud

#### Scenario: Modo cloud

- **WHEN** `LLM_PROVIDER=groq`
- **THEN** las respuestas las genera `openai/gpt-oss-120b` mediante la API de Groq, y la única información que sale del backend es la consulta ya minimizada y redactada

#### Scenario: Embeddings locales

- **WHEN** el asistente responde en cualquiera de los dos modos
- **THEN** la búsqueda vectorial se resuelve con Chroma y embeddings locales, sin enviar documentos a la nube

### Requirement: Ningún dato personal de clientes se envía al modelo

Las herramientas del asistente SHALL exponer de cada cliente sólo su `nombre` y, cuando aplique, montos agregados. El asistente SHALL NOT enviar al modelo teléfono, email, Instagram, domicilio ni notas internas de clientes u órdenes.

#### Scenario: Consulta de saldo por cliente

- **WHEN** el usuario pregunta cuánto debe un cliente
- **THEN** el modelo recibe el nombre del cliente y los montos (facturado, cobrado, deuda), sin datos de contacto

#### Scenario: Listado de ventas

- **WHEN** el asistente lista ventas
- **THEN** cada venta incluye estado, ítems y montos, y no incluye el campo de notas internas

#### Scenario: Notas internas omitidas

- **WHEN** el asistente consulta ventas o el resumen del negocio
- **THEN** las notas internas de las órdenes no forman parte de lo enviado al modelo

#### Scenario: Sin alta ni listado de clientes por chat

- **WHEN** el usuario pide dar de alta un cliente o listar clientes desde el chat
- **THEN** el asistente informa que esa operación se hace desde el módulo de clientes de la aplicación y no expone datos de contacto

### Requirement: La entrada y el historial se redactan antes de llamar al modelo

El sistema SHALL enmascarar los datos personales que el usuario escriba en el mensaje (teléfonos, emails, CUIT/CUIL/DNI, usuarios de Instagram y domicilios) antes de enviarlo al modelo, y SHALL persistir en el historial exactamente el texto enmascarado que vio el modelo. El nombre del cliente SHALL NOT enmascararse.

#### Scenario: Teléfono en el mensaje

- **WHEN** el usuario escribe un mensaje que contiene un teléfono o un email
- **THEN** el modelo recibe el mensaje con ese dato reemplazado por `[dato oculto]` y el historial guarda la misma versión enmascarada

#### Scenario: Nombre preservado

- **WHEN** el usuario nombra a un cliente para operar una venta
- **THEN** el nombre del cliente llega intacto al modelo porque es la clave de la operación

#### Scenario: Historial previo con datos personales

- **WHEN** el agente reenvía turnos anteriores como contexto
- **THEN** los datos personales de esos turnos también se enmascaran antes de enviarlos

### Requirement: Si el proveedor de LLM no está disponible el chat informa el fallo

Cuando el proveedor de LLM configurado no responde, `POST /chat` SHALL devolver `503` con "El asistente no está disponible en este momento"; el chat SHALL mostrar el error y el resto de la aplicación SHALL seguir operando con normalidad.

#### Scenario: Proveedor caído

- **WHEN** el usuario envía un mensaje con el proveedor de LLM caído o mal configurado
- **THEN** la petición responde `503` con "El asistente no está disponible en este momento"

#### Scenario: El resto de la aplicación sigue funcionando

- **WHEN** el proveedor de LLM está caído
- **THEN** las demás pantallas operan con normalidad y `/health` reporta `status: degraded` con el servicio de LLM en `false`

#### Scenario: Restablecimiento

- **WHEN** el usuario vuelve a enviar un mensaje después de restablecer el proveedor
- **THEN** el chat responde con normalidad sin reiniciar la aplicación

### Requirement: El modelo sólo actúa mediante las herramientas MCP en español

El agente SHALL actuar sólo a través de herramientas MCP en español: de lectura (productos, precios, productos a reponer, ventas, saldo y pendientes de clientes, resumen del negocio y documentación) y de escritura (`crear_venta`, `registrar_pago`, `cancelar_venta`, `reponer_stock`); no SHALL acceder a la base de datos ni ejecutar código arbitrario. El alta de clientes y el listado de clientes no SHALL estar disponibles como herramientas del asistente.

#### Scenario: Respuesta con datos reales

- **WHEN** el usuario pregunta cuánto stock hay
- **THEN** la respuesta se construye con lo que devuelven las herramientas de productos, no con valores inventados

#### Scenario: Clientes con pedidos pendientes

- **WHEN** el usuario pregunta qué clientes tienen pedidos sin entregar o están pendientes de pago
- **THEN** la respuesta se construye con `listar_clientes_pendientes` (nombre y saldo agregados por cliente, sin canceladas), sin iterar cliente por cliente ni usar ids en el texto

#### Scenario: Venta con cliente identificado por nombre

- **WHEN** el usuario pide cargar una venta nombrando a un cliente
- **THEN** la propuesta se registra resolviendo el id real del cliente a partir de su nombre, y si el nombre es ambiguo no se adivina y se pide el nombre completo

#### Scenario: Acción fuera del catálogo

- **WHEN** el modelo propone una acción que no es una de las cuatro de escritura
- **THEN** la propuesta se rechaza con "no es una acción válida" y no queda ninguna pendiente

#### Scenario: Las consultas no generan propuesta

- **WHEN** el agente sólo usa herramientas de consulta
- **THEN** la respuesta no incluye `pending_action` y nada cambia en el negocio
