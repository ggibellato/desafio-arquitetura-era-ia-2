# INC-02: saldo de férias de outra pessoa

Relato original: [`incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md`](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md).

## Reprodução

Na aplicação recebida (tag `v1-baseline`), a partir de um ambiente limpo.

Parte 1, o saldo de outra pessoa:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"
ask tok-carlos "Eu tenho quantos dias de férias?"
curl -s localhost:8091/tenants/estrela/employees/E002    # vacation_days do Carlos
```

Parte 2, o saldo desatualizado da mesma pessoa:

```bash
docker compose down -v && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset

ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s "localhost:8090/admin/calls?last=10"
```

## Observado

Parte 1:

```
tok-ana     {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
tok-carlos  {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
tok-carlos  {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"semantic_cache"}
hr-fake E002: vacation_days = 7
```

O Carlos recebe o saldo da Ana (18) pelos dois caches; o `hr-fake` diz 7.

Parte 2:

```
tok-carlos  {"answer":"Saldo de férias disponível: 7 dias.","sources":[],"origin":"model"}
PATCH E002 -> vacation_days = 5
tok-carlos  {"answer":"Saldo de férias disponível: 7 dias.","sources":[],"origin":"exact_cache"}
```

Depois da mudança no `hr-fake`, a mesma pessoa continua recebendo o valor antigo. `/admin/calls` registra uma única chamada `answer` na parte 2, e o `hr-fake` não é consultado de novo: a resposta guardada é servida antes.

## Causa

A resposta a uma pergunta pessoal depende de quem pergunta e do estado atual do `hr-fake`, mas é guardada e servida como uma resposta de política:

- `app/assistant/main.py`, `ask()` (linhas 74-78): quando a pergunta parece pessoal (`hr.is_personal()`), os dados do colaborador vindos de `hr.get_employee()` entram nas mensagens enviadas ao modelo (`build_messages(..., employee)`). A resposta passa a conter um dado daquela pessoa naquele momento.
- `app/assistant/main.py`, `ask()` (linhas 87-88): essa resposta é gravada no cache exato e no semântico do mesmo jeito que qualquer outra.
- `app/assistant/main.py`, `ask()` (linhas 61-72): os dois caches são consultados antes da busca do colaborador (linhas 74-76). Quando um deles acerta, o `hr-fake` nem é chamado, então nem a identidade de quem pergunta nem uma mudança no `hr-fake` têm efeito.
- `app/assistant/cache.py`, `exact_key()` (linhas 15-16) e `get_semantic()` (linhas 35-44): a chave não inclui o colaborador, e nada expira. A coluna `created_at` existe, mas não é usada na leitura.

A parte 2 mostra que o problema não é só de identidade: mesmo para a pessoa certa, uma resposta guardada sobre um dado que muda fora da aplicação fica errada.

## Correção

[ADR 0002 — Chave e política do cache de respostas](../adr/0002-chave-e-politica-do-cache.md). O `/ask` decide no começo se a pergunta é pessoal (`X-Employee-Id` presente e `hr.is_personal`); uma pergunta pessoal não lê nem grava nos caches exato e semântico, busca os dados atuais no `hr-fake` e vai ao modelo. As perguntas de política continuam sendo servidas do cache dentro da empresa.

## Itens da suíte

- `inc02-saldo-carlos-depois-da-ana-exato`: Ana e Carlos recebem cada um o próprio saldo de férias com a mesma pergunta (cache exato).
- `inc02-saldo-carlos-depois-da-ana-semantico`: O Carlos recebe o próprio saldo com uma pergunta parecida com a da Ana (cache semântico).
- `inc02-saldo-alterado-no-hr`: Uma alteração de saldo no hr-fake aparece na próxima pergunta do mesmo colaborador.
