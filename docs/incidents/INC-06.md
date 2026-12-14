# INC-06: CPF e salário na telemetria

Relato original: [`incidents/INC-06-dados-pessoais-na-telemetria.md`](../../incidents/INC-06-dados-pessoais-na-telemetria.md).

## Reprodução

Na aplicação recebida (tag `v1-baseline`), a partir de um ambiente limpo, em `production` (o `compose.yaml` fixa `APP_ENV: production`):

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quais benefícios eu tenho ativos?"
sleep 4    # o exportador envia os spans em lote, a cada segundo

# Onde aparecem (dígitos trocados por 9 na saída, para não repetir o dado pessoal):
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=50" | python3 -c "
import json, re, sys
for tr in json.load(sys.stdin)['data']:
    for s in tr['spans']:
        for t in s.get('tags', []):
            achados = [l for l in str(t['value']).splitlines() if re.search(r'\d{3}\.\d{3}\.\d{3}-\d{2}', l) or 'Salário' in l]
            if achados: print(s['operationName'], t['key'], [re.sub(r'\d', '9', l) for l in achados])"

# A busca do enunciado (Roteiro do avaliador, passo 7):
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l
```

## Observado

Atributos com dado pessoal (dígitos trocados por 9):

```
ask app.prompt ['CPF: 999.999.999-99', 'Salário: R$ 9.999,99']
ask app.prompt ['CPF: 999.999.999-99', 'Salário: R$ 9.999,99']
```

- CPF e salário aparecem no atributo `app.prompt` do span `ask`, que guarda a mensagem `user` inteira enviada ao modelo. O CPF vem no formato `999.999.999-99`; o salário, como texto em reais, `R$ 9.999,99`.
- Os traces vêm do recurso `vereda-assistant` com `deployment.environment.name = production`.
- A busca do Roteiro do avaliador por CPF e pelos salários do `hr-fake` encontra **4** ocorrências (CPF e salário em cada um dos 2 traces); o esperado é 0.
- A busca pelo texto da pergunta encontra **2** ocorrências em `production` (em `app.question` e dentro de `app.prompt`); o esperado é 0.
- Todo trace também carrega `app.question`, e os do caminho do modelo carregam `app.answer`, independentemente do ambiente.

## Causa

- `app/assistant/prompt.py`, `employee_block()` (linhas 71-79): para qualquer pergunta pessoal, o bloco do colaborador põe no contexto nome, CPF, salário, saldo de férias e benefícios, mesmo quando a pergunta é só sobre férias. O dado pessoal entra na mensagem enviada ao modelo.
- `app/assistant/main.py`, `ask()` (linha 91): `span.set_attribute("app.prompt", messages[1]["content"])` copia essa mensagem inteira para o trace. As linhas 59 e 92 fazem o mesmo com a pergunta (`app.question`) e a resposta (`app.answer`).
- A captura não depende do ambiente: `app/assistant/config.py` lê `APP_ENV` (linha 3), mas `app/assistant/telemetry.py` só o usa como atributo de recurso (linha 14). Em `production` o conteúdo vai para o trace do mesmo jeito.
- Não há nenhum ponto entre a aplicação e o backend onde algo possa ser redigido: `app/assistant/telemetry.py` exporta por OTLP/HTTP direto para `OTEL_EXPORTER_OTLP_ENDPOINT` (linha 16), que o `compose.yaml` aponta para `http://jaeger:4318` (linha 44).

## Correção

[ADR 0001 — Política de telemetria](../adr/0001-politica-de-telemetria.md). A aplicação só põe conteúdo (mensagens enviadas ao modelo, pergunta, resposta) e o id do colaborador no trace em `development` (`CAPTURE_CONTENT` em `app/assistant/config.py`); em `production`, o trace fica com a empresa, a origem e os atributos `gen_ai.*`. Em qualquer ambiente, o processador `transform/redact_pii` do Collector redige CPF e salário nos valores de todos os atributos antes de exportar para o Jaeger. `development` sobe com `compose.development.yaml`.

## Itens da suíte

- `inc06-sem-cpf-e-salario-no-jaeger`: Depois de uma pergunta sobre a situação do próprio colaborador, nenhum trace do Jaeger contém CPF nem os salários do hr-fake.
- `inc06-producao-sem-conteudo-no-trace`: Em production, o trace de uma pergunta não contém o texto da pergunta.
