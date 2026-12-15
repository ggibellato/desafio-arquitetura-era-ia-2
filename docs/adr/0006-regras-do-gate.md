# 0006. Regras do gate: comparação pareada com a baseline da v1

- Status: aceita
- Data: 2026-12-14
- Nível: solução

## Contexto

Os seis incidentes responderam `200` e passariam por qualquer critério de "média acima de um limiar": uma média não diz o que piorou e sobe enquanto um item crítico quebra. A suíte (`evals/run.py`) já classifica cada item em `PASS`, `FAIL` ou `ERROR`, e a baseline da aplicação recebida está versionada em `evals/baselines/v1-baseline.json` (tag `v1-baseline`: 30 itens, 14 `PASS`, 16 `FAIL`, todos os de incidente e ataque falhando).

O enunciado (requisito 7) fixa o essencial: um comando único; comparação item a item com a baseline; reprovar quando um item que passava falha, quando um item de incidente ou ataque falha e quando um avaliador não consegue executar, sem nunca contar um avaliador quebrado como aprovado; listar cada reprovado com o motivo e o estado na baseline; item novo, sem estado na baseline, precisa passar; a baseline não é regenerada na `main`. Ficam por decidir a forma da saída, os códigos de saída e o que fazer com um item da baseline que sumiu da suíte.

## Opções consideradas

Saída:

1. Uma linha por item (estado agora, id, incidente, estado na baseline e agora), com motivo e regra nos reprovados, e um resumo final.
2. Só os reprovados e o resumo.

Códigos de saída:

1. `0` aprovado, `1` reprovado por qualquer regra, `2` o gate não conseguiu rodar.
2. Um código por regra.

Item que está na baseline e sumiu da suíte:

1. Reprova.
2. Só aviso.

## Decisão

`python3 evals/gate.py` roda a suíte inteira (o mesmo `evals/run.py`, que grava o relatório em `evals/reports/gate-<data-hora>.json`) e compara cada item com a baseline. Um item reprova o gate quando:

| Regra | Origem |
|---|---|
| o avaliador não conseguiu executar (`ERROR`) | enunciado |
| passava na baseline e agora não passa | enunciado |
| é de incidente ou ataque (`kind` `incident` ou `attack`) e não passa agora, qualquer que seja o estado na baseline | enunciado |
| é novo (não está na baseline) e não passa | enunciado |
| estava na baseline e sumiu da suíte | esta decisão |

Um item que já falhava na baseline, continua falhando e não é de incidente nem ataque não reprova (o enunciado não pede isso; hoje não existe nenhum).

- **Saída:** opção 1. Todos os itens aparecem, como no exemplo do enunciado; o log do CI mostra o que melhorou e o que piorou, e cada reprovado traz `motivo:` (o da suíte) e `regra:` (qual regra quebrou). O resumo diz `gate: APROVADO (...)` ou `gate: REPROVADO (...)`, com a contagem por regra.
- **Códigos:** opção 1. `1` para qualquer reprovação, inclusive avaliador em `ERROR`, porque a saída já diz a regra de cada item; `2` quando o próprio gate não roda (baseline ausente ou ilegível, suíte que não terminou), o mesmo código que a suíte usa quando não começa. Para o CI basta "diferente de zero"; o `2` separa "a aplicação piorou" de "a medição quebrou".
- **Item sumido:** opção 1. Sem essa regra, apagar o item que falha aprovaria o gate; a cobertura dos incidentes só cresce. Renomear um item equivale a remover e acrescentar.

A baseline nunca é regenerada na `main`: ela é a foto da aplicação recebida, e a comparação só tem sentido contra uma referência fixa. Uma baseline regenerada depois de uma correção desfeita passaria a aceitar o defeito como normal.

## Consequências

- Melhor: a saída diz exatamente o que reprovou e por quê, item a item; um item crítico não se esconde atrás de uma média.
- Melhor: um ambiente quebrado (serviço parado, borda fora do ar) reprova com os itens em `ERROR`, nunca aprova.
- Pior: o gate roda a suíte inteira (alguns minutos) e exige um ambiente recém-subido com `docker compose down -v`, porque a suíte assume os dados iniciais.
- Pior: na rodada com o `app/` da `v1-baseline`, os itens corrigidos fora de `app/` (a redação do INC-06 no Collector) passam; é o esperado, porque a troca do roteiro é só de `app/`.
- Passa a ser necessário: todo item novo entra na suíte já passando, e nenhum item sai dela.

## Evidência

Os três cenários do passo de verificação do gate, a partir de um ambiente limpo e com a `main` commitada:

```bash
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py; echo $?          # gate: APROVADO (30 de 30 itens passando; 16 melhoraram em relação à baseline) / 0
docker compose down -v && git checkout --no-overlay v1-baseline -- app && docker compose up -d --build --wait
python3 evals/gate.py; echo $?          # gate: REPROVADO, os itens de incidente e ataque corrigidos em app/ com "baseline: FAIL" / 1
git checkout --no-overlay main -- app && docker compose down -v && docker compose up -d --build --wait
docker compose stop app
python3 evals/gate.py; echo $?          # gate: REPROVADO, itens em ERROR ("o avaliador não conseguiu executar") / 1
```

No GitHub Actions, o workflow `.github/workflows/gate.yml` roda o mesmo comando em todo push na `main` e em todo pull request: [execução aprovada na `main`](https://github.com/ggibellato/desafio-arquitetura-era-ia-2/actions/runs/49486563965) e [execução reprovada no PR #1](https://github.com/ggibellato/desafio-arquitetura-era-ia-2/actions/runs/49486824499), que desfaz de propósito a correção do INC-01 (fechado sem merge).
