# 0001. Passar a telemetria por um OpenTelemetry Collector

- Status: proposta
- Data: 2026-12-13
- Nível: solução

## Contexto

O [INC-06](../incidents/INC-06.md) mostrou CPF e salário de colaboradores nos traces do Jaeger de produção, que todo o time de engenharia acessa e que ficam guardados por semanas. Ao mesmo tempo, o suporte precisa ver o que o assistente recebeu para investigar reclamações.

Na aplicação recebida:

- a aplicação exporta os spans por OTLP/HTTP direto para o Jaeger (`OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318` no `compose.yaml`);
- o atributo `app.prompt` do span `ask` carrega a mensagem inteira enviada ao modelo, com o bloco do colaborador (CPF e salário); `app.question` e `app.answer` também vão para o trace, em qualquer ambiente;
- não existe nenhum ponto entre a aplicação e o backend onde um dado possa ser filtrado antes de ser gravado.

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

## Decisão

- **Caminho:** a aplicação exporta para o `otel-collector`, e só o Collector exporta para o Jaeger. A instrumentação fica num padrão aberto; o destino vira configuração do Collector, que é também a última barreira antes do backend.
- **Protocolo:** OTLP/HTTP de ponta a ponta. A aplicação já usa o exportador OTLP/HTTP (`opentelemetry-exporter-otlp-proto-http`), então só a variável de ambiente muda; o Collector recebe na 4318 e entrega em `http://jaeger:4318`, o mesmo endpoint que já funcionava neste compose.
- **Prontidão:** `condition: service_started`, como o compose recebido já faz com o Jaeger. Um erro de configuração faz o Collector sair com código 1, e `docker compose up --wait` falha com a mensagem `container ... exited (1)`. Os spans dos primeiros instantes da subida são reenviados pelo exportador da aplicação.
- O Collector não publica porta no host: só a aplicação fala com ele, dentro da rede do compose.

Em aberto, a decidir neste mesmo ADR: o que a aplicação captura em cada ambiente (`production` e `development`) e como o Collector redige CPF e salário antes de exportar.

## Consequências

- Melhor: existe um ponto único, fora da aplicação, onde se decide o que sai e para onde; trocar ou acrescentar um backend é mudança de configuração do Collector.
- Melhor: nenhuma imagem nova nem build adicional; a imagem é a oficial, fixada por versão (`otel/opentelemetry-collector-contrib:0.167.0`).
- Pior: um serviço a mais no caminho dos traces. Se o Collector cair, os traces deixam de chegar ao Jaeger (a aplicação continua respondendo).
- Pior: sem healthcheck, o compose não sabe se o Collector está pronto, só se o processo está de pé.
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
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=5"   # o trace chega pelo Collector
```

Itens da suíte que comprovam a política de telemetria: a definir junto com a captura por ambiente e a redação.
