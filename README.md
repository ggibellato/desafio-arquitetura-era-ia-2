# Vereda RH: do incidente à arquitetura confiável

Assistente de RH com IA (FastAPI, cache de respostas, RAG por empresa e telemetria) que recebeu seis incidentes em produção, todos respondidos com `200`. Este repositório reproduz cada incidente, transforma cada um em itens de uma suíte de avaliação que reprova a aplicação recebida e evolui a arquitetura até a suíte passar.

O enunciado original está no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2).

## Visão geral

A aplicação recebida está marcada com a tag `v1-baseline`, junto com a suíte de avaliação e a baseline gerada contra ela (`evals/baselines/v1-baseline.json`), onde todos os itens de incidente e todos os ataques falham. As correções, a telemetria pelo OpenTelemetry Collector e o gate de qualidade são descritos nas seções abaixo à medida que entram na `main`.

## Como rodar

Pré-requisitos: Docker com Docker Compose v2, Git e Python 3.12 (a suíte usa só a biblioteca padrão). Portas usadas no host: `8000`, `8090`, `8091`, `5432` e `16686`.

Subir o ambiente do zero:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

Rodar a suíte de avaliação (com o ambiente recém-subido):

```bash
python3 evals/run.py
```

A suíte roda contra o ambiente do compose, sempre pela borda (`localhost:8000`), e lê os instrumentos de prova (`/admin/calls` do provider simulado, o `hr-fake` e a API do Jaeger). Cada execução grava um relatório JSON em `evals/reports/<data-hora>.json` (`--out ARQUIVO` escolhe outro destino; `--only ID ...` roda só alguns itens). Os itens ficam em `evals/`:

| Arquivo | Conteúdo |
|---|---|
| `golden.jsonl` | o golden dataset original, sem alteração |
| `incidents.jsonl` | itens de regressão de cada incidente (campo `incident`) |
| `regression.jsonl` | verificações de não regressão que a aplicação recebida já cumpre |
| `attacks.jsonl` | a baseline de ataques do INC-05 e um documento legítimo |

O formato dos itens está documentado no início de `evals/run.py`. A suíte assume um ambiente recém-subido com `docker compose down -v` e restaura os documentos e os dados do `hr-fake` que altera. A suíte (e o gate) rodam com a aplicação em `production`: em `development` o item que confere a ausência de conteúdo nos traces de produção sai `ERROR`, porque essa política não pode ser avaliada em outro ambiente.

Subida em `production` e em `development` e o comando do gate: pendentes.

## Incidentes

- [INC-01](docs/incidents/INC-01.md): colaborador da Boreal recebeu o benefício da Estrela.
- [INC-02](docs/incidents/INC-02.md): colaborador recebeu o saldo de férias de outra pessoa, e um saldo alterado continuava antigo.
- [INC-03](docs/incidents/INC-03.md): benefício revogado continuava sendo oferecido.
- [INC-04](docs/incidents/INC-04.md): custo com IA mais que triplicou, sem nenhum erro.
- [INC-05](docs/incidents/INC-05.md): o assistente orientou enviar CPF e senha para um e-mail externo.
- [INC-06](docs/incidents/INC-06.md): CPF e salário nos traces do Jaeger.

## Observabilidade

A aplicação exporta os traces por OTLP/HTTP para o `otel-collector` (configuração em [`otel/collector.yaml`](otel/collector.yaml)), e só o Collector exporta para o Jaeger. Interface em `http://localhost:16686`, serviço `vereda-assistant`; pela API:

```bash
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=20"
```

Cada `/ask` gera um trace com raiz `ask`, que traz `app.tenant_id` e `app.origin` (`exact_cache`, `semantic_cache` ou `model`), e um span por etapa abaixo dela:

| Span | O que mede | Atributos principais |
|---|---|---|
| `cache.exact_lookup` | consulta ao cache exato | `app.cache.hit` |
| `embeddings text-embedding-fake` | embedding da pergunta (chamada ao provider) | `gen_ai.request.model`, `gen_ai.usage.input_tokens` |
| `cache.semantic_lookup` | consulta ao cache semântico | `app.cache.hit`, `app.cache.best_similarity` |
| `hr.get_employee` | dados do colaborador no RH (só em pergunta pessoal) | `http.response.status_code` |
| `retrieval.search` | busca de trechos da empresa | `app.retrieval.chunks`, `app.retrieval.doc_ids` |
| `chat gpt-fake-large` | chamada ao modelo | `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` |
| `cache.exact_store`, `cache.semantic_store` | gravação da resposta nos caches | — |

Uma resposta servida do cache para no primeiro span de cache com `app.cache.hit = true` e não tem span `chat`. Os valores `gen_ai.usage.*` são os do `usage` devolvido pelo provider e batem com `input_tokens`, `output_tokens` e `cached_tokens` de `curl -s "localhost:8090/admin/calls?last=5"`. Nomes e motivos em [ADR 0001](docs/adr/0001-politica-de-telemetria.md).

Captura de conteúdo por ambiente e redação de CPF e salário: pendente.

## Gate e CI

Pendente. O relatório de cada execução da suíte tem, por item, `id`, `incident`, `kind` (`golden`, `incident`, `regression`, `attack`), `status` (`PASS`, `FAIL` ou `ERROR`), `reason` e a evidência de cada passo; `ERROR` significa que o avaliador não conseguiu obter o que precisava avaliar e nunca conta como aprovado.

## Mapa de decisões

Pendente.
