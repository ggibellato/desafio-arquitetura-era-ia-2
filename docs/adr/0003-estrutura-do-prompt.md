# 0003. Estrutura do prompt: o que é fixo vem primeiro

- Status: aceita
- Data: 2026-12-14
- Nível: software

## Contexto

O [INC-04](../incidents/INC-04.md) mostrou o custo diário do provider subindo a partir de 12/08 sem nenhuma falha: as respostas continuaram certas, só mais caras e um pouco mais lentas. Nessa data entrou a feature que passa a data e a hora atuais ao modelo (`app/CHANGELOG.md`, 2026-08-12), colocada no **começo** da mensagem system:

```
Data e hora atual: 2026-12-13T18:48:44.081746-03:00

<manual fixo, ~1.440 tokens>
```

O cache de prompt do provider é por prefixo: ele compara a entrada serializada (system, depois user) com as chamadas dos últimos 5 minutos; um prefixo comum de 1.024 tokens ou mais é cobrado a 10% do preço de entrada (US$ 0,25 por milhão, contra US$ 2,50), e "qualquer caractere diferente no começo da entrada zera o aproveitamento daquele ponto em diante" (`provider-fake/README.md`, "Prompt caching"). Com o timestamp em microssegundos no começo, duas chamadas quaisquer têm só 40 caracteres em comum, e o manual, que se repete em toda chamada, nunca é aproveitado.

A feature de 12/08 é requisito: o modelo continua recebendo a data e a hora atuais em toda chamada (enunciado, requisito 4 e "Restrições").

Medido antes da correção, com o provider resetado, duas perguntas seguidas da Boreal que chegam ao modelo (`Qual a operadora do plano de saúde?` e `As férias coletivas são descontadas do saldo?`):

| Chamada `answer` | Entrada | Lida do cache | Custo (US$) |
|---|---|---|---|
| 1ª | 1.657 | 0 | 0,0044925 |
| 2ª | 1.643 | 0 | 0,0045175 |

## Opções consideradas

1. Manual fixo no começo da mensagem system e a data e a hora no fim dela.
2. Mensagem system só com o manual; a data e a hora na mensagem user, entre `QUESTION:` e `CONTEXT:` (a primeira linha da mensagem user precisa ser `TASK: answer`).
3. Manter a data no começo, arredondada ao minuto ou à hora.

## Decisão

Opção 1: o que é fixo vem primeiro, o que varia por último. A mensagem system passa a ser o manual seguido de `Data e hora atual: <timestamp>`. O prefixo comum entre duas chamadas passa a ser o manual inteiro, e a data continua nas instruções do modelo, como a feature descreve; a mudança é uma linha em `prompt.system_prompt()`.

- A opção 2 aproveitaria só alguns tokens a mais (`<|user|>`, `TASK: answer`, `QUESTION: `) e tiraria a data das instruções, mudando a feature.
- A opção 3 volta a zerar o cache a cada virada de minuto ou de hora e reduz a precisão da feature: o mesmo tipo de cache que quebra em silêncio.

A conta, para a segunda chamada (US$ 2,50 por milhão de tokens de entrada, US$ 0,25 por milhão lido do cache, US$ 10,00 por milhão de saída):

| | Fora do cache | Lida do cache | Saída | Custo (US$) |
|---|---|---|---|---|
| Antes | 1.643 × 2,50 = 0,0041075 | 0 | 41 × 10,00 = 0,00041 | 0,0045175 |
| Depois | 235 × 2,50 = 0,0005875 | 1.408 × 0,25 = 0,000352 | 41 × 10,00 = 0,00041 | 0,0013495 |

Economia por chamada que reaproveita o prefixo: 1.408 × (2,50 − 0,25) / 1.000.000 = US$ 0,003168, cerca de 70% do custo da chamada. Na latência simulada (0,4 ms por token de entrada fora do cache), são cerca de 0,56 s a menos por chamada.

## Consequências

- Melhor: toda chamada ao modelo até 5 minutos depois de outra aproveita os ~1.400 tokens do manual, qualquer que seja a pergunta, a empresa ou o contexto recuperado (o prefixo comum termina na data e não depende da mensagem user).
- Melhor: a data e a hora continuam em toda chamada, com a mesma precisão.
- Passa a ser regra: nada que varia por chamada entra antes do manual. Uma mudança futura no começo do system prompt volta a zerar o cache sem erro nenhum; o item `inc04-prefixo-no-cache-do-provider` da suíte e o atributo `gen_ai.usage.cache_read.input_tokens` do span `chat gpt-fake-large` existem para pegar isso.
- Pior: nenhum efeito sobre a resposta (o modelo simulado lê a pergunta e o contexto da mensagem user), mas, com um modelo real, a posição da data dentro das instruções pode mudar quanto peso ele dá a ela; vale observar perguntas sobre prazos.

## Evidência

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"   # a chamada answer mais recente: cached_tokens 1408
curl -s localhost:8090/admin/usage            # gpt-fake-large: cached_tokens 1408
```

Em `development` (ver "Como rodar" no README), o span `chat gpt-fake-large` da segunda chamada mostra `Data e hora atual: ...` no fim da mensagem system, em `gen_ai.input.messages`, e `gen_ai.usage.cache_read.input_tokens` igual ao `cached_tokens` de `/admin/calls`.

Item da suíte: `inc04-prefixo-no-cache-do-provider`.
