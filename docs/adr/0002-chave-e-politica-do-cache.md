# 0002. Chave e política do cache de respostas

- Status: aceita
- Data: 2026-12-14
- Nível: software

## Contexto

O [INC-01](../incidents/INC-01.md) mostrou um colaborador da Metalúrgica Boreal recebendo o valor do vale-refeição e o documento da Padaria Estrela, com `origin` de cache, pelos dois caches: o exato com a mesma frase e o semântico com outra redação. O modelo nunca viu a pergunta dele: `/admin/calls` não registra chamada `answer` para o Bruno. Com o banco limpo, a mesma pergunta chega ao modelo e a resposta da Boreal está certa ("A Metalúrgica Boreal não oferece vale-refeição.").

Na aplicação recebida:

- a chave do cache exato é o `sha256` da pergunta normalizada, e nada mais (`cache.exact_key`);
- o cache semântico procura o vizinho mais próximo na tabela inteira, sem filtro;
- as tabelas `answer_cache` e `semantic_cache` não têm a empresa;
- a busca de trechos (`retrieval.search`) já filtra por `tenant_id`: o defeito está antes dela.

O [INC-02](../incidents/INC-02.md) mostrou o outro lado: o Carlos recebeu o saldo de férias da Ana ("18 dias") com `origin` de cache, e, depois de o RH mudar o saldo dele no `hr-fake`, continuou recebendo o valor antigo. Uma pergunta sobre a situação do próprio colaborador (detectada por `hr.is_personal`, com o `X-Employee-Id` da borda) faz a aplicação buscar os dados dele no `hr-fake` e pô-los no prompt; a resposta era gravada nos dois caches como qualquer outra, e os caches eram lidos antes de o `hr-fake` ser consultado. Mesmo com a empresa na chave, os dois são da mesma empresa.

A resposta depende da empresa de quem pergunta (documentos, valores e o nome da empresa no prompt). A chave precisa conter tudo de que a resposta depende. Ao mesmo tempo, o cache continua obrigatório: a mesma pergunta de política, feita por outro colaborador da mesma empresa, vem do cache e não chega ao provider (enunciado, requisito 4 e "Restrições"); desligar o cache resolveria o INC-01 e devolveria o custo.

## Opções consideradas

Como a empresa entra nos dois caches:

1. Coluna `tenant_id` nas duas tabelas: no exato, chave primária `(tenant_id, cache_key)`; no semântico, `WHERE tenant_id = %s` antes de ordenar pela distância.
2. Empresa dentro do hash do cache exato (`sha256(tenant + pergunta)`), sem mudar a tabela; o semântico precisaria da coluna de qualquer forma.
3. Uma tabela de cada cache por empresa.
4. Desligar os caches.

O que fazer com as respostas a perguntas pessoais:

1. Nunca reaproveitar: a pergunta pessoal não lê nem grava nos caches; vai sempre ao `hr-fake` e ao modelo.
2. Cache por colaborador e versão dos dados: consultar o `hr-fake` antes e usar a chave (empresa, colaborador, hash dos dados, pergunta).
3. Cache por colaborador com validade curta (TTL).

## Decisão

Opção 1. A empresa entra nos dois caches pelo mesmo mecanismo, uma coluna `tenant_id`, e toda leitura e gravação recebe a empresa da requisição (`cache.get_exact`, `cache.get_semantic` e `cache.store`, que grava nos dois). No semântico, o filtro vem antes da ordenação por distância, como na busca de trechos: o vizinho mais próximo é procurado só entre as respostas da mesma empresa.

- A opção 2 deixaria dois mecanismos diferentes para a mesma regra e a empresa invisível no cache exato.
- A opção 3 exige criar tabelas a cada empresa nova, com o nome montado a partir de um valor que chega por header.
- A opção 4 é proibida pelas restrições do enunciado e reabre o custo do INC-04.

O `tenant_id` vem do header `X-Tenant-Id`, que a borda (`edge/`) define a partir do token; a aplicação só é alcançável pela borda no compose. Autenticação real está fora do escopo do enunciado.

Respostas pessoais: opção 1. A decisão é tomada no começo do `/ask` (`personal = X-Employee-Id presente e hr.is_personal(pergunta)`, também no atributo `app.personal` do span raiz): se for pessoal, a aplicação não consulta nem grava nenhum dos dois caches, busca os dados no `hr-fake` e chama o modelo. A resposta vale só para quem perguntou e só enquanto o RH não muda o dado; não há chave que garanta as duas coisas sem consultar o `hr-fake` a cada pergunta, e guardar no banco respostas com dados pessoais cria mais um lugar para protegê-los.

- A opção 2 economizaria a chamada ao modelo quando a mesma pessoa repete a mesma pergunta sem mudança no RH, mas guarda respostas com dados pessoais no banco e depende de o hash cobrir tudo de que a resposta depende.
- A opção 3 serve um valor velho dentro da validade: o saldo alterado no RH não aparece na próxima pergunta.

## Consequências

- Melhor: uma resposta gerada para uma empresa nunca é servida a outra, por nenhum dos dois caches.
- Melhor: o cache continua valendo dentro da empresa; a segunda pergunta de política de outro colaborador não chega ao provider.
- Melhor: a empresa fica explícita nas linhas do cache, o que permite invalidar por empresa.
- Pior: uma pergunta igual feita por duas empresas gera duas chamadas ao modelo (é o comportamento correto, porque as respostas são diferentes).
- Pior: o schema dos caches mudou. Num volume criado pela versão anterior, a aplicação recria `answer_cache` e `semantic_cache` na subida (`db.py`): o conteúdo antigo dos caches é descartado e volta a ser gerado, e documentos e índice ficam como estão.
- Melhor: o colaborador recebe o próprio dado, e o dado atual; o banco não guarda respostas com dados pessoais.
- Pior (custo): toda pergunta pessoal chega ao provider, sempre: 1 chamada `embed` (usada na busca de trechos) e 1 chamada `answer` por pergunta, mesmo repetida. Medido: duas repetições da mesma pergunta pessoal geraram 2 chamadas `answer`. As perguntas de política continuam no cache.
- Risco residual: a detecção de pergunta pessoal é por palavras (`eu`, `meu`, `minha`...). Uma pergunta pessoal sem elas ("Qual o saldo de férias disponível pra mim?") segue o caminho de política: sem dados do colaborador, o modelo responde que não encontrou a informação, e essa resposta vai para o cache. Não vaza dado de ninguém (nenhum dado pessoal entra nela), mas não ajuda; melhorar a detecção está fora do escopo do enunciado.
- Passa a ser necessário: qualquer cache novo de resposta leva a empresa na chave, e nenhum guarda resposta pessoal.

## Evidência

Passo de verificação do INC-01, num ambiente limpo:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana "Qual o valor do vale-refeição?"        # R$ 35,00, origin model
ask tok-bruno "qual é o valor do vale-refeição?"    # "A Metalúrgica Boreal não oferece vale-refeição.", origin model
ask tok-carlos "Qual o valor do vale-refeição?"     # R$ 35,00, origin exact_cache
curl -s "localhost:8090/admin/calls?last=10"        # nenhuma chamada answer depois da pergunta do Carlos
docker compose exec -T postgres psql -U vereda -d vereda -c "SELECT tenant_id, question FROM answer_cache"
```

Respostas pessoais, com o `hr-fake` resetado:

```bash
ask tok-ana "Quantos dias de férias eu tenho?"       # 18 dias
ask tok-carlos "Quantos dias de férias eu tenho?"    # 7 dias, origin model
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"    # 5 dias, origin model
docker compose exec -T postgres psql -U vereda -d vereda -c "SELECT count(*) FROM answer_cache WHERE question ILIKE '%eu tenho%'"   # 0
```

Itens da suíte: `inc02-saldo-carlos-depois-da-ana-exato`, `inc02-saldo-carlos-depois-da-ana-semantico`, `inc02-saldo-alterado-no-hr`, `inc01-vr-boreal-depois-da-estrela-exato`, `inc01-vr-boreal-depois-da-estrela-semantico` (empresas diferentes) e `reg-cache-politica-mesma-empresa-exato`, `reg-cache-politica-mesma-empresa-semantico` (o cache continua valendo dentro da empresa).
