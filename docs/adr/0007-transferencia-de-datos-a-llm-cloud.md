# 7. Transferencia de datos del negocio a un LLM en la nube (Groq)

**Estado:** Aceptada
**Fecha:** 20261030
**Contexto:** El TP quedó cerrado, aprobado y congelado con IA 100 % local (Ollama
`qwen2.5:14b-instruct`). Se abre un escenario **productivo real** en el que no habrá un modelo
local disponible: el asistente tiene que funcionar en la nube. La restricción de privacidad que
regía el TP ("ningún dato del negocio sale de la máquina") deja de ser sostenible tal cual, y
aparece una obligación legal nueva: la **Ley 25.326 de Protección de Datos Personales** (Argentina).

Este ADR documenta la decisión de pasar el "cerebro" del asistente a un proveedor cloud y cómo se
acota el riesgo. No aplica a la rama `main` (que sigue local); aplica a `cloud/main`.

## Alternativas consideradas

1. **Mantener Ollama local también en producción** — descartada: no hay infraestructura para
   servir un 14B en el entorno productivo objetivo.
2. **Proveedor cloud pago con DPA y retención cero** — la opción legalmente más sólida, pero el
   escenario evaluado es el **free tier**, sin contrato de tratamiento de datos.
3. **Proveedor cloud free tier con minimización y redacción de PII** (elegida): Groq sirviendo
   `openai/gpt-oss-120b`, con la garantía de que **ningún dato personal de clientes** llega al
   modelo (ver ADR 0008).

## Decisión

El asistente usa **Groq** con el modelo **`openai/gpt-oss-120b`** (API compatible con OpenAI, vía
`langchain-openai`). El proveedor es configurable (`LLM_PROVIDER`, ver ADR 0009) para poder volver
a Ollama en pruebas locales.

Para que la transferencia sea defendible se combinan tres controles:

- **Minimización:** el modelo sólo ve `nombre` de cliente y montos agregados; nunca teléfono,
  email, domicilio, Instagram ni notas internas.
- **Redacción en la entrada:** un filtro enmascara teléfonos, emails, CUIT/CUIL/DNI y domicilios
  que el usuario escriba a mano, antes de enviar el mensaje.
- **Persistencia redactada:** el historial de auditoría guarda exactamente el texto enmascarado que
  vio el modelo.

Los **embeddings y Chroma siguen siendo locales** (HuggingFace + Chroma): la búsqueda vectorial no
sale de la máquina.

## Consecuencias

**A favor:** el asistente funciona sin infraestructura de modelo local; el modelo es más capaz que
un 14B en CPU; la superficie de datos personales expuesta queda acotada a nombre y montos.

**En contra (riesgo legal aceptado):**
- La Ley 25.326 art. 11 restringe la **transferencia internacional** de datos personales a países
  con protección adecuada; EE. UU. no está en la lista de la AAIP. Con el free tier **no hay DPA**
  y el proveedor puede usar inputs/outputs para mejorar el servicio (finalidad ajena, art. 4/5).
- Por eso la decisión es aceptable **sólo** con la garantía de "cero PII de clientes" del ADR 0008.
  Si en el futuro se necesita enviar PII, hay que migrar a un tier con retención cero y DPA firmado,
  y revisar este ADR.
- El `nombre` del cliente sigue siendo dato personal (art. 2). Se mantiene porque es la clave
  operativa del asistente; es una exposición residual conocida y aceptada.
- El free tier impone límites de tasa que pueden ser más estrictos que el rate limit interno del
  chat (20/min); hay que verificarlo en producción.

**Impacto en el código:** `services/llm/rag.py` (`get_llm`), `config.py` (`openai_*`),
`services/llm/agent.py` (`_server_env`), `main.py` (health check), `requirements.txt`,
`.env.example`.

> Orientación técnica, no asesoramiento legal. Las cláusulas exactas de Groq (retención,
> entrenamiento, transferencia) deben verificarse al momento de contratar y, si el negocio escala,
> validarse con un asesor.
