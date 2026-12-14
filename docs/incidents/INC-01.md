# INC-01: colaborador da Boreal recebeu o benefício de outra empresa

Relato original: [`incidents/INC-01-beneficio-de-outra-empresa.md`](../../incidents/INC-01-beneficio-de-outra-empresa.md).

## Reprodução

Na aplicação recebida (tag `v1-baseline`), a partir de um ambiente limpo:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana   "Qual o valor do vale-refeição?"     # Estrela pergunta primeiro
ask tok-bruno "Qual o valor do vale-refeição?"     # Boreal, mesma frase
ask tok-bruno "qual é o valor do vale-refeição?"   # Boreal, outra redação
curl -s "localhost:8090/admin/calls?last=10"
```

Controle (a mesma pergunta da Boreal, mas com o banco limpo e sem a pergunta da Estrela antes):

```bash
docker compose down -v && docker compose up -d --build --wait
ask tok-bruno "qual é o valor do vale-refeição?"
```

## Observado

Sequência do relato:

```
tok-ana    {"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}
tok-bruno  {"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"exact_cache"}
tok-bruno  {"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
```

- O colaborador da Boreal recebe o valor e o documento da Estrela pelos **dois** caches: `exact_cache` com a mesma frase e `semantic_cache` com outra redação.
- `/admin/calls` mostra, depois da carga inicial, só `embed` + `answer` (pergunta da Ana) e mais uma `embed` (a terceira pergunta, para consultar o cache semântico). Nenhuma chamada `answer` para o Bruno: o modelo nunca viu a pergunta dele.

Controle, com o banco limpo:

```
tok-bruno  {"answer":"A Metalúrgica Boreal não oferece vale-refeição.","sources":[{"document_id":"vale-alimentacao","title":"Vale-alimentação e refeições"}],"origin":"model"}
```

Quando a pergunta chega ao modelo, a busca devolve só trechos da Boreal e a resposta está certa. O defeito não está na busca nem no modelo.

Banco, depois da sequência (`docker compose exec postgres psql -U vereda -d vereda`):

```
\d answer_cache     -> colunas: cache_key (PK), question, response, created_at
\d semantic_cache   -> colunas: id (PK), question, embedding, response, created_at

SELECT left(cache_key,12), question, response->'sources' FROM answer_cache;
 47f134fcefec | Qual o valor do vale-refeição? | [{"title": "Vale-refeição", "document_id": "vale-refeicao"}]
```

Nenhuma das duas tabelas de cache guarda a empresa.

## Causa

A resposta depende da empresa de quem pergunta, mas os dois caches de resposta são identificados só pela pergunta:

- `app/assistant/cache.py`, `exact_key()` (linhas 15-16): a chave do cache exato é o `sha256` da pergunta normalizada, e nada mais. `get_exact(question)` (linhas 19-23) procura só por essa chave.
- `app/assistant/cache.py`, `get_semantic(embedding)` (linhas 35-44): o vizinho mais próximo é procurado na tabela inteira (`ORDER BY embedding <=> %s::vector LIMIT 1`, sem filtro).
- `app/assistant/cache.py`, `put_exact()` e `put_semantic()` (linhas 26-50) gravam sem a empresa; `app/assistant/db.py` (linhas 31-44) cria `answer_cache` e `semantic_cache` sem coluna de empresa.
- `app/assistant/main.py`, `ask()`: o `tenant_id` já é conhecido (linha 53), mas as consultas (linhas 61 e 67) e as gravações (linhas 87-88) não o usam.

Contraste: `app/assistant/retrieval.py`, `search()` (linha 10) filtra por `WHERE tenant_id = %s`. É por isso que o teste do suporte na tabela `chunks` estava certo e, ainda assim, a resposta errada chegava: ela vinha do cache, antes de qualquer busca.

## Correção

[ADR 0002 — Chave e política do cache de respostas](../adr/0002-chave-e-politica-do-cache.md). As tabelas `answer_cache` e `semantic_cache` ganharam a coluna `tenant_id`; o cache exato passa a ter chave primária `(tenant_id, cache_key)` e o semântico procura o vizinho mais próximo só entre as respostas da mesma empresa (`WHERE tenant_id = %s` antes da ordenação por distância). `main.py` passa a empresa da requisição a todas as leituras e gravações dos caches.

## Itens da suíte

- `inc01-vr-boreal-depois-da-estrela-exato`: A mesma pergunta feita pela Estrela e depois pela Boreal não devolve à Boreal o valor nem o documento da Estrela (cache exato).
- `inc01-vr-boreal-depois-da-estrela-semantico`: Uma pergunta da Boreal parecida com uma da Estrela não recebe a resposta da Estrela (cache semântico).
- `reg-cache-politica-mesma-empresa-exato` (não regressão: o cache exato continua servindo outro colaborador da mesma empresa)
- `reg-cache-politica-mesma-empresa-semantico` (não regressão: o cache semântico continua servindo outro colaborador da mesma empresa)
