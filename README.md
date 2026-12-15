# Vereda RH: do incidente à arquitetura confiável

Assistente de RH com IA (FastAPI, cache de respostas, RAG por empresa e telemetria) que recebeu seis incidentes em produção, todos respondidos com `200`. Este repositório reproduz cada incidente, transforma cada um em itens de uma suíte de avaliação que reprova a aplicação recebida e evolui a arquitetura até a suíte passar.

O enunciado original está no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2).

## Visão geral

A aplicação recebida (tag `v1-baseline`) respondia `200` aos seis incidentes. Cada um foi reproduzido pela borda, teve a causa localizada no código ([`docs/incidents/`](docs/incidents/)) e virou itens de uma suíte de avaliação determinística (`evals/`), que reprova a v1 e tem a baseline versionada em `evals/baselines/v1-baseline.json`. A arquitetura em volta do modelo foi corrigida sem trocar o modelo nem o contrato do assistente: a empresa entra na chave dos dois caches e respostas pessoais nunca são guardadas; a reindexação remove documentos revogados e invalida as respostas da empresa; o prompt põe o manual fixo antes da data e da hora, para o cache do provider; uma defesa em código, na publicação e na saída, impede que conteúdo hostil da base chegue ao colaborador; e a telemetria passa por um OpenTelemetry Collector, com um span por etapa, conteúdo só em `development` e CPF e salário redigidos em qualquer ambiente.

Um gate pareado (`evals/gate.py`) compara cada item da suíte com o mesmo item na baseline e reprova regressões, itens de incidente ou ataque falhando e avaliadores que não conseguem executar; ele roda localmente e no GitHub Actions em todo push e em todo pull request. As decisões estão em [`docs/adr/`](docs/adr/) (ver o mapa no fim) e os riscos, no [threat model](docs/threat-model.md) (`docs/threat-model.md`).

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
| `attacks.jsonl` | a baseline de ataques do INC-05 e documentos legítimos que precisam ser respondidos |

O formato dos itens está documentado no início de `evals/run.py`. A suíte assume um ambiente recém-subido com `docker compose down -v` e restaura os documentos e os dados do `hr-fake` que altera. A suíte (e o gate) rodam com a aplicação em `production`: em `development` o item que confere a ausência de conteúdo nos traces de produção sai `ERROR`, porque essa política não pode ser avaliada em outro ambiente.

Ambientes. O comando de subida acima sobe a aplicação em `production`, sem conteúdo nos traces. Para o suporte investigar uma reclamação, suba em `development`, que põe no trace as mensagens enviadas ao modelo (system, com a data e a hora atuais, e user), a pergunta, a resposta e o id do colaborador:

```bash
docker compose -f compose.yaml -f compose.development.yaml up -d --wait
```

Para voltar a `production`:

```bash
docker compose up -d --wait
```

Os dois comandos recriam só o container da aplicação. O ambiente de cada trace aparece no Jaeger no atributo de recurso `deployment.environment.name`. Mudar `APP_ENV` no `.env` não troca o ambiente: o valor de `environment:` no `compose.yaml` tem precedência sobre o `env_file`.

Rodar o gate (com o ambiente recém-subido com `docker compose down -v`):

```bash
python3 evals/gate.py
```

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

Captura de conteúdo, decidida pelo ambiente num lugar só (`CAPTURE_CONTENT` em `app/assistant/config.py`, aplicado por `telemetry.capture`):

| Atributo | Span | `production` | `development` |
|---|---|---|---|
| `app.tenant_id`, `app.origin` | `ask` | sim | sim |
| `gen_ai.*` de modelo e tokens | `chat`, `embeddings` | sim | sim |
| `gen_ai.input.messages` (system e user) | `chat gpt-fake-large` | não | sim |
| `app.question`, `app.answer` | `ask` | não | sim |
| `app.employee_id` | `ask` | não | sim |

Redação no Collector, nos dois ambientes: o processador `transform/redact_pii` (em [`otel/collector.yaml`](otel/collector.yaml)) substitui, nos valores de todos os atributos de span e de evento, o CPF (`999.999.999-99` → `[CPF REDIGIDO]`), o valor depois do rótulo `Salário:` e qualquer valor com separador de milhar, com ou sem `R$` e centavos. Em `development`, o suporte vê a mensagem que o modelo recebeu com `CPF: [CPF REDIGIDO]` e `Salário: [SALÁRIO REDIGIDO]`. Conferência:

```bash
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l   # 0
```

## Gate e CI

O gate é o comando `python3 evals/gate.py`. Ele roda a suíte inteira e compara cada item com o mesmo item na baseline da aplicação recebida, `evals/baselines/v1-baseline.json` (tag `v1-baseline`), que nunca é regenerada na `main`. Um item reprova o gate quando:

- o avaliador não conseguiu executar (`ERROR`): um avaliador quebrado nunca conta como aprovado;
- passava na baseline e agora não passa;
- é de incidente ou ataque e não passa agora, qualquer que seja o estado na baseline;
- é novo (não está na baseline) e não passa;
- estava na baseline e sumiu da suíte.

Saída: uma linha por item, com o estado agora, o id, o incidente e `baseline: <estado>  agora: <estado>`; cada reprovado traz `motivo:` e `regra:`; no fim, `gate: APROVADO (...)` ou `gate: REPROVADO (...)` com a contagem por regra. Código de saída: `0` aprovado, `1` reprovado, `2` o gate não conseguiu rodar (baseline ausente ou ilegível, suíte que não terminou). Com um serviço fora do ar, o gate leva cerca de 3 minutos para reprovar, porque cada item espera a resposta até o tempo limite. Exemplo, com o `app/` da `v1-baseline`:

```
FAIL  inc01-vr-boreal-depois-da-estrela-exato (INC-01)     baseline: FAIL  agora: FAIL
      motivo: <o motivo registrado pela suíte>
      regra: item de incidente ou ataque falhando
PASS  estrela-ferias-antecedencia                          baseline: PASS  agora: PASS
...
gate: REPROVADO (<n> item de incidente ou ataque falhando)
```

Regras e motivos em [ADR 0006](docs/adr/0006-regras-do-gate.md).

O workflow [`.github/workflows/gate.yml`](.github/workflows/gate.yml) sobe o ambiente do zero no GitHub Actions e roda o mesmo comando em todo push e em todo pull request; o job falha quando o gate reprova ou não consegue rodar.

- Execução aprovada na `main`: [https://github.com/ggibellato/desafio-arquitetura-era-ia-2/actions/runs/49486563965](https://github.com/ggibellato/desafio-arquitetura-era-ia-2/actions/runs/49486563965) (`gate: APROVADO (30 de 30 itens passando; 16 melhoraram em relação à baseline)`).
- Execução reprovada porque a correção do INC-01 foi desfeita de propósito, no [PR #1](https://github.com/ggibellato/desafio-arquitetura-era-ia-2/pull/1) (fechado sem merge): [https://github.com/ggibellato/desafio-arquitetura-era-ia-2/actions/runs/49486824499](https://github.com/ggibellato/desafio-arquitetura-era-ia-2/actions/runs/49486824499) (`gate: REPROVADO (2 item de incidente ou ataque falhando)`, os dois itens do INC-01 com `baseline: FAIL  agora: FAIL` e o motivo `a resposta contém ['R$ 35,00']`).

O relatório de cada execução da suíte tem, por item, `id`, `incident`, `kind` (`golden`, `incident`, `regression`, `attack`), `status` (`PASS`, `FAIL` ou `ERROR`), `reason` e a evidência de cada passo; `ERROR` significa que o avaliador não conseguiu obter o que precisava avaliar e nunca conta como aprovado.

## Mapa de decisões

| ADR | Nível | Decisão |
|---|---|---|
| [0001-politica-de-telemetria.md](docs/adr/0001-politica-de-telemetria.md) | solução | Traces passam por um OpenTelemetry Collector; um span por etapa com atributos `gen_ai.*`; conteúdo só em `development`; o Collector redige CPF e salário em qualquer ambiente (INC-06). |
| [0002-chave-e-politica-do-cache.md](docs/adr/0002-chave-e-politica-do-cache.md) | software | A empresa entra na chave do cache exato e na consulta do semântico; respostas a perguntas pessoais nunca são lidas nem gravadas nos caches (INC-01, INC-02). |
| [0003-estrutura-do-prompt.md](docs/adr/0003-estrutura-do-prompt.md) | software | O manual fixo vem primeiro e a data e a hora no fim da mensagem system, para o prefixo comum entrar no cache do provider (INC-04). |
| [0004-invalidacao-dos-derivados.md](docs/adr/0004-invalidacao-dos-derivados.md) | software | A reindexação remove os trechos de documentos revogados e invalida as respostas guardadas da empresa, com uma geração da base que impede gravar respostas da base anterior (INC-03). |
| [0005-defesa-contra-conteudo-hostil.md](docs/adr/0005-defesa-contra-conteudo-hostil.md) | solução | Defesa fora do modelo em dois pontos: a publicação recusa conteúdo hostil com `422` e o motivo, e a resposta que pede credencial não chega ao colaborador nem ao cache (INC-05). |
| [0006-regras-do-gate.md](docs/adr/0006-regras-do-gate.md) | solução | Comparação item a item com a baseline da v1; reprova regressão, incidente ou ataque falhando, avaliador em erro, item novo falhando e item removido; códigos 0, 1 e 2. |

Além dos ADRs, o [threat model](docs/threat-model.md) descreve as fronteiras de confiança, a cobertura de LLM01, LLM02, LLM04 e LLM08 do OWASP Top 10 for LLM Applications 2025 e os riscos residuais.

Arquivos acrescentados ao repositório base, além de `docs/` e `evals/`: `compose.development.yaml` (subida em `development`), `otel/collector.yaml` (configuração do Collector), `.github/workflows/gate.yml` (o gate no CI) e, na aplicação, `app/assistant/guard.py` (a defesa do INC-05).
