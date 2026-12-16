#!/bin/sh
set -e

PORT="${PORT:-8000}"

if [ "${SKIP_KB_INGEST:-0}" != "1" ]; then
  python - <<'PY'
from app.services.llm import vector_store
try:
    count = vector_store.ingest_knowledge_base(force=False)
    print(f"KB lista: {count} fragmentos")
except Exception as exc:
    print(f"KB ingest omitida: {exc}")
PY
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT"