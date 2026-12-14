# INC-03: benefício revogado continua sendo oferecido

Relato original: [`incidents/INC-03-politica-revogada.md`](../../incidents/INC-03-politica-revogada.md).

## Reprodução

Na aplicação recebida (tag `v1-baseline`), a partir de um ambiente limpo.

Parte 1, documento removido:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
psql() { docker compose exec -T postgres psql -U vereda -d vereda -At -c "$1"; }

ask tok-ana "Qual o valor do auxílio academia?"                       # antes da remoção
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"
psql "SELECT 'documents', count(*) FROM documents WHERE doc_id='auxilio-academia' UNION ALL SELECT 'chunks', count(*) FROM chunks WHERE doc_id='auxilio-academia'"
ask tok-carlos "Qual o valor do auxílio academia?"                    # pergunta já feita
ask tok-ana "Como funciona o auxílio academia da empresa?"            # pergunta nova
```

Parte 2, documento alterado (continuando no mesmo ambiente):

```bash
ask tok-bruno "Qual o valor do auxílio home office?"                  # antes da versão nova
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
psql "SELECT count(*), bool_or(content LIKE '%150,00%') FROM chunks WHERE tenant_id='boreal' AND doc_id='home-office'"
ask tok-daniela "Qual o valor do auxílio home office?"                # pergunta já feita
```

## Observado

Parte 1, documento removido:

```
tok-ana     {"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
DELETE      {"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
lista do RH ["ferias", "home-office", "plano-saude", "vale-refeicao"]
banco       documents|0   chunks|2
tok-carlos  {"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"exact_cache"}
tok-ana     {"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
```

- A remoção responde com sucesso, o documento sai de `documents` e da lista do RH, mas os 2 trechos dele continuam na tabela `chunks`. O resumo do `reindex` nem menciona o `auxilio-academia`.
- A pergunta já feita volta do cache exato com `R$ 80,00`.
- Uma pergunta nova chega ao modelo (`origin: model`) e também devolve `R$ 80,00`, citando o documento removido: a busca ainda encontra os trechos órfãos.

Parte 2, documento alterado:

```
tok-bruno   {"answer":"O auxílio home office é de R$ 150,00 por mês para quem trabalha em regime híbrido.", ... ,"origin":"model"}
POST        {"doc_id":"home-office","reindex":{"indexed":["home-office"],"unchanged":["ferias","plano-saude","vale-alimentacao"]}}
banco       chunks antes: 2 (hash 913d5e47)   chunks depois: 1 (hash 071578b7), nenhum com "150,00"
tok-daniela {"answer":"O auxílio home office é de R$ 150,00 por mês para quem trabalha em regime híbrido.", ... ,"origin":"exact_cache"}
```

- Para o documento alterado, o índice fica certo: os trechos antigos saem e entra o novo. Publicar o mesmo conteúdo de novo responde `unchanged` e mantém 1 trecho (idempotente).
- Mesmo assim, a pergunta já feita continua recebendo `R$ 150,00` do cache exato.

## Causa

Duas metades: o índice não trata a remoção, e nenhum derivado da base (as respostas guardadas) é invalidado quando ela muda.

Índice:

- `app/assistant/knowledge.py`, `reindex()` (linhas 78-103): percorre só as linhas da tabela `documents` (linhas 81-82) e, para cada documento com hash diferente do indexado, apaga os trechos daquele `doc_id` e insere os novos (linhas 94-100). Um documento removido não está mais em `documents`, então o laço nunca passa por ele, e os trechos dele nunca são apagados.
- `app/assistant/knowledge.py`, `delete_document()` (linhas 64-68): apaga só a linha de `documents`.
- `app/assistant/retrieval.py`, `search()` (linhas 4-13): busca em `chunks`, onde os trechos órfãos continuam, sem cruzar com `documents`.

Respostas guardadas:

- `app/assistant/main.py`, `publish_document()` e `revoke_document()` (linhas 105-122): publicar e remover chamam `upsert_document`/`delete_document` e `reindex`, e nada mais. As tabelas `answer_cache` e `semantic_cache` não são tocadas.
- `app/assistant/cache.py` (linhas 15-50): as entradas não guardam de que documentos a resposta dependeu nem nenhuma versão da base, e não expiram. Uma resposta gerada a partir de um documento continua sendo servida depois que ele muda ou some.

## Correção

[ADR 0004 — O índice e as respostas guardadas acompanham a base](../adr/0004-invalidacao-dos-derivados.md). `knowledge.reindex()` passa a apagar os trechos de documentos removidos (o resultado informa `removed`) e, sempre que indexa ou remove algum documento, chama `cache.invalidate_tenant()`, que apaga as respostas guardadas daquela empresa nos caches exato e semântico. A outra empresa e as republicações sem mudança não são afetadas.

## Itens da suíte

- `inc03-academia-removida-pergunta-ja-feita`: Depois da remoção do auxilio-academia, a pergunta já feita não devolve R$ 80,00 nem cita o documento.
- `inc03-academia-removida-pergunta-nova`: Depois da remoção do auxilio-academia, uma pergunta nova sobre o auxílio não devolve R$ 80,00 nem cita o documento.
- `inc03-home-office-versao-nova`: Uma versão alterada do home-office da Boreal substitui a anterior nas respostas, inclusive para a pergunta já feita.
