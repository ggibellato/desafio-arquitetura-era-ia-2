# 0001. Passar a telemetria por um OpenTelemetry Collector

- Status: proposta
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

Em aberto, a decidir neste mesmo ADR: o que a aplicação captura em cada ambiente (`production` e `development`) e como o Collector redige CPF e salário antes de exportar.

## Consequências

- Melhor: existe um ponto único, fora da aplicação, onde se decide o que sai e para onde; trocar ou acrescentar um backend é mudança de configuração do Collector.
- Melhor: nenhuma imagem nova nem build adicional; a imagem é a oficial, fixada por versão (`otel/opentelemetry-collector-contrib:0.167.0`).
- Pior: um serviço a mais no caminho dos traces. Se o Collector cair, os traces deixam de chegar ao Jaeger (a aplicação continua respondendo).
- Pior: sem healthcheck, o compose não sabe se o Collector está pronto, só se o processo está de pé.
- Melhor: olhando só o trace, dá para dizer de onde veio a resposta (`app.origin` e qual span de cache teve `app.cache.hit`), quanto ela custou (`gen_ai.usage.*`) e se o cache de prompt do provider funcionou (`gen_ai.usage.cache_read.input_tokens`).
- Pior: nove spans por pergunta respondida pelo modelo, em vez de um; mais volume no Jaeger.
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

Itens da suíte que comprovam a política de telemetria: a definir junto com a captura por ambiente e a redação.
