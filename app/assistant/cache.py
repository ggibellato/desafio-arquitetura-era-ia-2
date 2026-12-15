"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector), sempre dentro da empresa.

A resposta depende da empresa de quem pergunta (documentos e valores diferentes), então a empresa
faz parte da chave nos dois caches. Ver docs/adr/0002-chave-e-politica-do-cache.md."""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db, telemetry


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()


def get_exact(tenant_id: str, question: str) -> dict | None:
    with telemetry.tracer.start_as_current_span("cache.exact_lookup") as span, db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE tenant_id = %s AND cache_key = %s",
                           (tenant_id, exact_key(question))).fetchone()
        span.set_attribute("app.cache.hit", row is not None)
    return row[0] if row else None


def get_semantic(tenant_id: str, embedding: list[float]) -> tuple[dict, float] | None:
    vector = db.vector_literal(embedding)
    with telemetry.tracer.start_as_current_span("cache.semantic_lookup") as span, db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE tenant_id = %s ORDER BY embedding <=> %s::vector LIMIT 1",
            (vector, tenant_id, vector),
        ).fetchone()
        similarity = float(row[1]) if row else None
        hit = similarity is not None and similarity >= config.SEMANTIC_CACHE_THRESHOLD
        span.set_attribute("app.cache.hit", hit)
        if similarity is not None:
            span.set_attribute("app.cache.best_similarity", similarity)
    return (row[0], similarity) if hit else None


def generation(tenant_id: str) -> int:
    """A geração atual da base da empresa (lida antes da busca de trechos)."""
    with db.connect() as conn:
        row = conn.execute("SELECT generation FROM knowledge_generation WHERE tenant_id = %s", (tenant_id,)).fetchone()
    return row[0] if row else 0


def store(tenant_id: str, question: str, embedding: list[float], response: dict, seen_generation: int) -> bool:
    """Grava a resposta nos dois caches, se a base não mudou desde `seen_generation`.

    A linha da geração fica travada (FOR SHARE) até o fim da transação: uma invalidação concorrente
    espera esta gravação terminar e então a apaga, ou já mudou a geração e esta gravação não acontece.
    """
    with db.connect() as conn, conn.transaction():
        row = conn.execute("SELECT generation FROM knowledge_generation WHERE tenant_id = %s FOR SHARE",
                           (tenant_id,)).fetchone()
        if (row[0] if row else 0) != seen_generation:
            return False
        with telemetry.tracer.start_as_current_span("cache.exact_store"):
            conn.execute(
                "INSERT INTO answer_cache (tenant_id, cache_key, question, response) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
                (tenant_id, exact_key(question), question, Jsonb(response)),
            )
        with telemetry.tracer.start_as_current_span("cache.semantic_store"):
            conn.execute("INSERT INTO semantic_cache (tenant_id, question, embedding, response) "
                         "VALUES (%s, %s, %s::vector, %s)",
                         (tenant_id, question, db.vector_literal(embedding), Jsonb(response)))
    return True


def invalidate_tenant(tenant_id: str) -> int:
    """Apaga as respostas guardadas da empresa nos dois caches: elas foram derivadas de uma base que mudou.
    Ver docs/adr/0004-invalidacao-dos-derivados.md."""
    with telemetry.tracer.start_as_current_span("cache.invalidate_tenant") as span, db.connect() as conn, \
            conn.transaction():
        # Muda a geração primeiro: uma gravação em andamento com a geração antiga não entra mais.
        conn.execute("INSERT INTO knowledge_generation (tenant_id, generation) VALUES (%s, 1) "
                     "ON CONFLICT (tenant_id) DO UPDATE SET generation = knowledge_generation.generation + 1",
                     (tenant_id,))
        removed = conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s", (tenant_id,)).rowcount
        removed += conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s", (tenant_id,)).rowcount
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.cache.invalidated", removed)
    return removed
