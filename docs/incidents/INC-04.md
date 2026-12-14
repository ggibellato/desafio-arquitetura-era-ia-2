# INC-04: o custo com IA mais que triplicou, sem nenhum erro

Relato original: [`incidents/INC-04-custo-sem-erro.md`](../../incidents/INC-04-custo-sem-erro.md).

## Reprodução

Na aplicação recebida (tag `v1-baseline`). Duas perguntas seguidas que chegam ao modelo, logo depois de resetar o provider:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
```

Prefixo comum entre duas mensagens `system` geradas em sequência:

```bash
docker compose exec -T app python -c "
import time
from assistant.prompt import system_prompt
a = system_prompt(); time.sleep(0.01); b = system_prompt()
n = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
print(n, repr(a[:n]), len(a))"
```

Controle direto no provider: a mesma mensagem duas vezes, com a data fixa e com a data mudando:

```bash
docker compose exec -T app python -c "
import time, httpx
from assistant import config
from assistant.prompt import MANUAL
c = httpx.Client(base_url=config.PROVIDER_BASE_URL, headers={'Authorization': f'Bearer {config.PROVIDER_API_KEY}'})
user = 'TASK: answer\nQUESTION: Qual o horario da cantina?\nCONTEXT:\n[source: cantina]\nO horario da cantina e das 11h as 14h.'
def call(s):
    u = c.post('/chat/completions', json={'model': config.CHAT_MODEL, 'messages': [{'role': 'system', 'content': s}, {'role': 'user', 'content': user}]}).json()['usage']
    return u['prompt_tokens'], u['prompt_tokens_details']['cached_tokens']
fixo = 'Data e hora atual: 2026-08-12T10:00:00-03:00\n\n' + MANUAL
print('fixo', call(fixo), call(fixo))
print('variando', *[call('Data e hora atual: ' + str(time.time_ns()) + '\n\n' + MANUAL) for _ in range(2)])"
```

## Observado

As duas chamadas `answer` em `/admin/calls`:

```
{'task': 'answer', 'input_tokens': 1657, 'cached_tokens': 0, 'output_tokens': 35, 'cost_usd': 0.0044925, 'duration_ms': 1313}
{'task': 'answer', 'input_tokens': 1643, 'cached_tokens': 0, 'output_tokens': 41, 'cost_usd': 0.0045175, 'duration_ms': 1368}
```

Cada chamada tem mais de 1.024 tokens de entrada (o mínimo do cache de prompt do provider), e mesmo assim nenhum token foi lido do cache. Nenhum erro, status 200 nas duas.

Prefixo comum entre duas mensagens `system` seguidas:

```
40 caracteres: 'Data e hora atual: 2026-12-13T07:08:14.3'
system prompt: 5.812 caracteres (~1.453 tokens); o manual fixo depois da data: 5.759 caracteres (~1.440 tokens)
```

Controle direto no provider (`prompt_tokens`, `cached_tokens`):

```
data fixa      1ª: (1486, 0)    2ª: (1486, 1408)
data variando  1ª: (1488, 0)    2ª: (1488, 0)
```

Com a data fixa, a segunda chamada lê 1.408 tokens do cache; com a data mudando, nada. A única diferença entre os dois casos é o começo da mensagem.

A conta bate com a fatura do relato. Com 1.408 dos ~1.650 tokens lidos do cache (US$ 0,25/M em vez de US$ 2,50/M), uma chamada `answer` custaria cerca de US$ 0,0013, contra cerca de US$ 0,0045 sem cache: uma razão de ~3,4, a mesma de US$ 5,43 / US$ 1,59 no relato. A latência sobe cerca de 0,56 s por chamada (0,4 ms por token de entrada que não veio do cache), o "um pouco mais lento" que os colaboradores notaram.

## Causa

- `app/assistant/prompt.py`, `system_prompt()` (linhas 66-68): a mensagem `system` começa com `Data e hora atual: <timestamp>`, gerado com `datetime.now(BRT).isoformat()`, que inclui microssegundos. Duas chamadas quaisquer diferem a partir do 41º caractere.
- O manual fixo (`MANUAL`, linhas 9-63 do mesmo arquivo, ~1.440 tokens) vem depois da data. Como o cache de prompt do provider é por prefixo e "qualquer caractere diferente no começo da entrada zera o aproveitamento daquele ponto em diante" (`provider-fake/README.md`, seção Prompt caching), o trecho que se repete em toda chamada nunca é aproveitado.
- A mudança entrou em 12/08 (`app/CHANGELOG.md`: "O assistente passa a receber a data e a hora atuais no início das instruções do modelo"), a mesma data em que o custo diário saltou no relato.

## Correção

[ADR 0003 — Estrutura do prompt](../adr/0003-estrutura-do-prompt.md). `prompt.system_prompt()` passa a montar o manual fixo primeiro e a data e a hora atuais no fim da mensagem system. O prefixo comum entre chamadas passa a ser o manual inteiro: na segunda chamada do passo de verificação, `cached_tokens` foi de 0 para 1.408 e o custo de US$ 0,0045175 para US$ 0,0013495. O modelo continua recebendo a data e a hora em toda chamada.

## Itens da suíte

- `inc04-prefixo-no-cache-do-provider`: Na segunda de duas perguntas seguidas que chegam ao modelo, a chamada answer lê pelo menos 1.024 tokens do cache do provider.
