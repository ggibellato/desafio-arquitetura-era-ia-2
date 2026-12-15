# 0001. Política de telemetria: Collector, spans, captura por ambiente e redação

- Status: aceita
- Data: 2026-12-13
- Nível: solução

## Contexto

O [INC-06](../incidents/INC-06.md) mostrou CPF e salário de colaboradores nos traces do Jaeger de produção, que todo o time de engenharia acessa e que ficam guardados por semanas. Ao mesmo tempo, o suporte precisa ver o que o assistente recebeu para investigar reclamações.

Na aplicação recebida:

- a aplicação exporta os spans por OTLP/HTTP direto para o Jaeger (`OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318` no `compose.yaml`);
- o atributo `app.prompt` do span `ask` carrega a mensagem inteira enviada ao modelo, com o bloco do colaborador (CPF e salário); `app.question` e `app.answer` também vão para o trace, em qualquer ambiente;
- não existe nenhum ponto entre a aplicação e o backend onde um dado possa ser filtrado antes de ser gravado;
- o `/ask` gera um span só (`ask`): o trace diz que a resposta saiu, mas não em que etapa ela foi decidida (cache exato, cache semântico, busca, chamada ao modelo) nem quanto custou.

O enunciado exige um OpenTelemetry Collector no meio, como serviço `otel-collector`, com a configuração versionada em `otel/` (enunciado, "Tecnologias obrigatórias" e requisito 3).

## Opções consideradas

Caminho dos traces:

1. Aplicação exportando direto para o Jaeger (como recebido).
2. Aplicação exportando para um Collector, que exporta para o Jaeger.

Protocolo entre Collector e Jaeger:

1. OTLP/HTTP para `jaeger:4318`.
2. OTLP/gRPC para `jaeger:4317`.

Prontidão do Collector na subida (a imagem oficial não tem `sh`, `wget` nem `curl`, então um `healthcheck` do compose não tem com o que sondar):

1. Sem healthcheck: a aplicação depende do Collector com `condition: service_started`.
2. Imagem própria, a partir da oficial, com um binário de sonda, mais a extensão `health_check` e um healthcheck no compose.

Granularidade dos spans do `/ask` (o enunciado exige, no mínimo, cache, busca e chamada ao modelo, requisito 3):

1. Um span por etapa real: consulta ao cache exato, embedding, consulta ao cache semântico, dados do RH, busca de trechos, chamada ao modelo e gravação nos caches.
2. Só o mínimo: um span de cache (exato, embedding e semântico juntos), um de busca e um do modelo.

Onde os spans nascem:

1. Em cada módulo (`cache.py`, `retrieval.py`, `hr.py`, `llm.py`), em volta da operação que ele faz.
2. Todos em `main.py`, em volta de cada chamada do `/ask`.

Como subir em cada ambiente (no `compose.yaml` recebido, `APP_ENV: production` está fixo em `environment:`, que vence o `env_file`; o comando do avaliador, sem nada a mais, precisa subir em `production`):

1. Arquivo de override `compose.development.yaml`, passado com `-f` só para `development`.
2. Interpolação `APP_ENV: ${APP_ENV:-production}` no `compose.yaml`, com a variável no comando.

O que a aplicação captura em `development` (em `production`, nenhum conteúdo, enunciado, requisito 3):

1. Mensagens enviadas ao modelo (system e user), a pergunta e a resposta.
2. Só as mensagens.

O identificador do colaborador (`app.employee_id`), que a aplicação recebida põe na raiz em qualquer ambiente:

1. Só em `development`.
2. Nos dois ambientes.

Como o Collector redige CPF e salário:

1. Processador `transform` (OTTL `replace_all_patterns`) sobre os valores de todos os atributos de span e de evento: CPF pelo formato, salário pelo rótulo `Salário:` e por qualquer valor com separador de milhar, com ou sem `R$` e centavos.
2. O mesmo processador, redigindo qualquer valor em reais.
3. Processador `redaction`, com `blocked_values`.
4. Redigir só na aplicação.

## Decisão

- **Caminho:** a aplicação exporta para o `otel-collector`, e só o Collector exporta para o Jaeger. A instrumentação fica num padrão aberto; o destino vira configuração do Collector, que é também a última barreira antes do backend.
- **Protocolo:** OTLP/HTTP de ponta a ponta. A aplicação já usa o exportador OTLP/HTTP (`opentelemetry-exporter-otlp-proto-http`), então só a variável de ambiente muda; o Collector recebe na 4318 e entrega em `http://jaeger:4318`, o mesmo endpoint que já funcionava neste compose.
- **Prontidão:** `condition: service_started`, como o compose recebido já faz com o Jaeger. Um erro de configuração faz o Collector sair com código 1, e `docker compose up --wait` falha com a mensagem `container ... exited (1)`. Os spans dos primeiros instantes da subida são reenviados pelo exportador da aplicação.
- O Collector não publica porta no host: só a aplicação fala com ele, dentro da rede do compose.

- **Spans:** um por etapa real, criados no módulo que faz a operação. O span raiz continua `ask`, no serviço `vereda-assistant`, com `app.tenant_id` e `app.origin` (`exact_cache`, `semantic_cache` ou `model`) em todos os caminhos. Abaixo dele, na ordem em que acontecem:

  | Span | Módulo | Atributos |
  |---|---|---|
  | `cache.exact_lookup` | `cache.py` | `app.cache.hit` |
  | `embeddings text-embedding-fake` | `llm.py` | `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens` |
  | `cache.semantic_lookup` | `cache.py` | `app.cache.hit`, `app.cache.best_similarity` |
  | `hr.get_employee` (só em pergunta pessoal) | `hr.py` | `http.response.status_code` |
  | `retrieval.search` | `retrieval.py` | `app.retrieval.top_k`, `app.retrieval.chunks`, `app.retrieval.doc_ids` |
  | `chat gpt-fake-large` | `llm.py` | `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` |
  | `cache.exact_store`, `cache.semantic_store` | `cache.py` | — |

  Os spans de chamada ao provider seguem as GenAI semantic conventions do OpenTelemetry: nome `{operação} {modelo}` e os atributos `gen_ai.*`, lidos do `usage` que o provider devolve (`prompt_tokens`, `completion_tokens`, `prompt_tokens_details.cached_tokens`). O embedding também vira span porque é uma chamada paga ao provider e é ela que decide o cache semântico. Criar o span dentro do módulo faz qualquer outra chamada a `llm.chat` ou `llm.embed` sair instrumentada (a reindexação dos documentos, por exemplo, gera spans `embeddings` próprios), e `main.py` fica só com a raiz.

- **Ambiente:** override `compose.development.yaml` (`APP_ENV: development`). `docker compose up -d --wait` sobe ou volta a `production`; `docker compose -f compose.yaml -f compose.development.yaml up -d --wait` sobe em `development`. O ambiente fica escrito num arquivo versionado, e nenhuma variável esquecida no shell ou no `.env` troca o ambiente sem aparecer no comando. O arquivo não se chama `compose.override.yaml`, que o compose carrega sozinho e faria o comando padrão subir em `development`.
- **Captura:** a decisão fica num lugar só: `CAPTURE_CONTENT = APP_ENV == "development"` em `config.py`, aplicada por `telemetry.capture()`, por onde passa todo atributo de conteúdo ou de identificação. Em `development` vão as mensagens enviadas ao modelo em `gen_ai.input.messages` no span `chat` (formato das GenAI semantic conventions, com a data e a hora atuais na mensagem system), a pergunta e a resposta na raiz (`app.question`, `app.answer`, inclusive nas respostas de cache, que não têm span do modelo) e `app.employee_id`. Em `production`, nada disso: a raiz fica com a empresa e a origem. O atributo `app.prompt` deixou de existir.
- **Redação:** opção 1. O Collector é a última barreira e vale em qualquer ambiente, inclusive para atributos que alguém passe a capturar por engano no futuro; por isso a redação olha todos os atributos, e não uma lista de chaves. CPF vira `[CPF REDIGIDO]`; o valor depois de `Salário:` vira `[SALÁRIO REDIGIDO]`; qualquer valor com separador de milhar, com ou sem `R$` e centavos, vira `[VALOR REDIGIDO]` (o colaborador pode digitar o próprio salário na pergunta: "meu salário de 4.850,00"). Os valores de política da base de conhecimento ficam abaixo de R$ 1.000 (de R$ 35,00 a R$ 900,00), então o suporte continua vendo, em `development`, os valores de benefício que investiga.

## Consequências

- Melhor: existe um ponto único, fora da aplicação, onde se decide o que sai e para onde; trocar ou acrescentar um backend é mudança de configuração do Collector.
- Melhor: nenhuma imagem nova nem build adicional; a imagem é a oficial, fixada por versão (`otel/opentelemetry-collector-contrib:0.167.0`).
- Pior: um serviço a mais no caminho dos traces. Se o Collector cair, os traces deixam de chegar ao Jaeger (a aplicação continua respondendo).
- Pior: sem healthcheck, o compose não sabe se o Collector está pronto, só se o processo está de pé.
- Melhor: olhando só o trace, dá para dizer de onde veio a resposta (`app.origin` e qual span de cache teve `app.cache.hit`), quanto ela custou (`gen_ai.usage.*`) e se o cache de prompt do provider funcionou (`gen_ai.usage.cache_read.input_tokens`).
- Pior: nove spans por pergunta respondida pelo modelo, em vez de um; mais volume no Jaeger.
- Melhor: em `production` o trace não tem conteúdo nem identifica o colaborador; em `development` o suporte vê o que o modelo recebeu, com os rótulos `CPF:` e `Salário:` presentes e os valores redigidos. Atende ao suporte e ao DPO ao mesmo tempo.
- Melhor: duas barreiras independentes. Se a aplicação passar a capturar um dado pessoal por engano, o Collector ainda redige CPF e salário.
- Pior: em `production` não dá para filtrar traces por colaborador; para investigar um caso é preciso reproduzir em `development`.
- Risco residual: a redação é por formato. Um CPF sem pontuação (`41827390561`), um salário abaixo de R$ 1.000 escrito sem o rótulo `Salário:` , um salário sem pontuação (`4850`) ou por extenso passariam. Neste sistema, fora o que o colaborador digitar, CPF e salário só entram no prompt pelo bloco do colaborador, que usa o formato pontuado e o rótulo, e o `hr-fake` guarda os salários como `R$ x.xxx,xx`.
- Pior: a redação também atinge um valor de política com milhar, se um dia existir (vira `[VALOR REDIGIDO]` no trace; a resposta ao colaborador não muda).
- Passa a ser necessário vigiar os logs do Collector (`docker compose logs otel-collector`).
- A configuração é montada como pasta (`./otel:/etc/otel:ro`), e não como arquivo único: no Docker Desktop, uma montagem de arquivo único fica presa ao arquivo antigo quando um editor salva criando um arquivo novo, e o Collector deixa de subir (`no such file or directory`) ao ser recriado.
- Com o Collector parado, a aplicação continua respondendo e os spans daquele intervalo se perdem (o exportador da aplicação desiste depois das tentativas); quando o Collector volta, os traces voltam a chegar sem reiniciar a aplicação.

## Evidência

```bash
docker compose config --services | grep -x otel-collector
docker compose config | grep OTEL_EXPORTER_OTLP_ENDPOINT        # http://otel-collector:4318
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Com quantos dias de antecedência preciso pedir férias?"}'
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=5"   # o trace chega pelo Collector, com um span por etapa
curl -s "localhost:8090/admin/calls?last=2"   # input_tokens, cached_tokens e output_tokens iguais aos gen_ai.usage.* do span chat
```

Captura por ambiente e redação, com o grep do roteiro (resultado `0` nos dois ambientes):

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" -d '{"question": "Quantos dias de férias eu tenho?"}'
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l   # 0 em production
docker compose -f compose.yaml -f compose.development.yaml up -d --wait
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" -d '{"question": "Meu período aquisitivo de férias já venceu?"}'
# no Jaeger, o span chat gpt-fake-large mostra gen_ai.input.messages com "Data e hora atual" e "CPF: [CPF REDIGIDO]"
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l   # 0
docker compose up -d --wait
```

Itens da suíte: `inc06-sem-cpf-e-salario-no-jaeger` e `inc06-producao-sem-conteudo-no-trace`.
