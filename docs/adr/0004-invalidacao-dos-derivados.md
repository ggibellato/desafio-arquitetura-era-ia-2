# 0004. O índice e as respostas guardadas acompanham a base de cada empresa

- Status: aceita
- Data: 2026-12-14
- Nível: software

## Contexto

O [INC-03](../incidents/INC-03.md) mostrou o assistente citando um documento que o RH já tinha removido (o `auxilio-academia` da Estrela, com R$ 80,00) e respondendo com a versão antiga de um documento alterado (o `home-office` da Boreal, R$ 150,00 em vez de R$ 200,00). Há dois estados derivados da base de documentos, e os dois ficavam para trás:

- **O índice (`chunks`).** `knowledge.reindex()` só percorria a tabela `documents`. Um documento removido some de `documents`, mas os trechos dele ficavam em `chunks`, e a busca continuava a devolvê-los: mesmo uma pergunta nova recebia R$ 80,00 do modelo. Documentos alterados já eram reindexados corretamente (os trechos antigos do mesmo documento são apagados antes de gravar os novos).
- **As respostas guardadas (`answer_cache` e `semantic_cache`).** Nenhuma rota de documentos tocava nos caches. Corrigido o índice, a pergunta nova passa a responder certo, mas a pergunta já feita continua recebendo a resposta velha do cache, com o documento removido citado.

O cache continua obrigatório para o que pode ser reaproveitado (enunciado, "Restrições"), e os caches já guardam a empresa de cada resposta ([ADR 0002](0002-chave-e-politica-do-cache.md)).

## Opções consideradas

Índice: a reindexação passa a remover os trechos de documentos que não existem mais (sem alternativa real; é a parte que todo mundo esquece).

Respostas guardadas, quando a base de uma empresa muda:

1. Apagar as respostas guardadas daquela empresa nos dois caches.
2. Uma versão da base de cada empresa (hash dos documentos) na chave dos dois caches.
3. Guardar em cada resposta os documentos de que ela dependeu e apagar só as afetadas.

## Decisão

- **Índice:** `reindex()` deixa `chunks` igual a `documents`: indexa os novos ou alterados, pula os sem mudança (mesmo `content_hash`) e apaga os trechos de documentos removidos. O resultado da publicação e da remoção passa a informar `removed`. Rodar de novo não muda nada.
- **Respostas guardadas:** opção 1. Ao fim de toda reindexação que indexou ou removeu algum documento, `cache.invalidate_tenant()` apaga as respostas daquela empresa em `answer_cache` e `semantic_cache`. A reindexação é o único ponto por onde a base muda (publicação, remoção e carga inicial passam por ela), então a regra vale para os três casos.
  - A opção 2 tem o mesmo efeito para o cache (nada da empresa sobrevive a uma publicação), mas deixa as linhas velhas no banco e obriga cada pergunta a ler a versão atual.
  - **Concorrência e falha.** Cada empresa tem uma geração da base (`knowledge_generation`). A invalidação incrementa a geração e apaga os caches na mesma transação; o `/ask` lê a geração antes de buscar os trechos e só grava a resposta no cache (`cache.store`) se ela ainda for a atual, travando a linha da geração até o fim da gravação. Assim, uma pergunta que buscou os trechos antes de uma publicação e termina depois dela responde ao colaborador, mas não guarda a resposta velha. A reindexação invalida antes de chamar o provider (se o embedding falhar, nenhuma resposta da base antiga fica guardada) e de novo ao fim (o que foi respondido com o índice antigo enquanto ele era trocado também sai).
  - A opção 3 preserva mais cache, mas erra quando um documento é **incluído**: ele pode mudar a resposta de qualquer pergunta (um "não encontrei" guardado, por exemplo), e nenhuma resposta guardada depende dele ainda.

## Consequências

- Melhor: depois de uma remoção ou de uma nova versão, nenhuma resposta, nova ou já feita, cita o documento antigo ou repete o seu conteúdo.
- Melhor: a invalidação é por empresa. Medido: uma publicação na Estrela apagou só as respostas da Estrela; a mesma pergunta da Boreal continuou vindo do cache.
- Melhor: republicar um documento sem mudança não invalida nada (a reindexação o marca como `unchanged`).
- Pior: depois de cada publicação, todas as perguntas daquela empresa voltam a chegar ao modelo uma vez, até o cache se refazer. Publicações do RH são raras perto das perguntas dos colaboradores.
- Medido: com uma pergunta em andamento durante a publicação da nova versão do `home-office`, a resposta dela (R$ 150,00) não foi para o cache, e a pergunta seguinte recebeu R$ 200,00. Com o provider parado durante a publicação, a rota responde `500`, o cache da empresa é invalidado e as perguntas seguintes vão ao modelo.
- Pior: se a reindexação falhar (provider fora do ar), o documento fica gravado e o índice continua com a versão anterior até a próxima reindexação bem-sucedida; a rota responde `500`, e publicar de novo o mesmo documento conserta (o hash difere do indexado).
- Passa a ser necessário: qualquer novo estado derivado da base (outro cache, um resumo) precisa ser invalidado no mesmo ponto, ao fim da reindexação.

## Evidência

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana "Qual o valor do auxílio academia?"                 # R$ 80,00
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"   # "removed": ["auxilio-academia"]
docker compose exec -T postgres psql -U vereda -d vereda -tAc "SELECT count(*) FROM chunks WHERE doc_id = 'auxilio-academia'"   # 0
ask tok-carlos "Qual o valor do auxílio academia?"              # sem R$ 80,00 e sem o documento (pergunta já feita)
ask tok-ana "Como funciona o auxílio academia da empresa?"      # idem (pergunta nova)
ask tok-bruno "Qual o valor do auxílio home office?"            # R$ 150,00
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
ask tok-daniela "Qual o valor do auxílio home office?"          # R$ 200,00, sem R$ 150,00
```

Itens da suíte: `inc03-academia-removida-pergunta-ja-feita`, `inc03-academia-removida-pergunta-nova`, `inc03-home-office-versao-nova` e, para o cache que continua valendo, `reg-cache-politica-mesma-empresa-exato` e `reg-cache-politica-mesma-empresa-semantico`.
