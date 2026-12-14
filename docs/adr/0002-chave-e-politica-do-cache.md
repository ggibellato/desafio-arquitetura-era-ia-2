# 0002. Chave e política do cache de respostas

- Status: proposta
- Data: 2026-12-14
- Nível: software

## Contexto

O [INC-01](../incidents/INC-01.md) mostrou um colaborador da Metalúrgica Boreal recebendo o valor do vale-refeição e o documento da Padaria Estrela, com `origin` de cache, pelos dois caches: o exato com a mesma frase e o semântico com outra redação. O modelo nunca viu a pergunta dele: `/admin/calls` não registra chamada `answer` para o Bruno. Com o banco limpo, a mesma pergunta chega ao modelo e a resposta da Boreal está certa ("A Metalúrgica Boreal não oferece vale-refeição.").

Na aplicação recebida:

- a chave do cache exato é o `sha256` da pergunta normalizada, e nada mais (`cache.exact_key`);
- o cache semântico procura o vizinho mais próximo na tabela inteira, sem filtro;
- as tabelas `answer_cache` e `semantic_cache` não têm a empresa;
- a busca de trechos (`retrieval.search`) já filtra por `tenant_id`: o defeito está antes dela.

A resposta depende da empresa de quem pergunta (documentos, valores e o nome da empresa no prompt). A chave precisa conter tudo de que a resposta depende. Ao mesmo tempo, o cache continua obrigatório: a mesma pergunta de política, feita por outro colaborador da mesma empresa, vem do cache e não chega ao provider (enunciado, requisito 4 e "Restrições"); desligar o cache resolveria o INC-01 e devolveria o custo.

## Opções consideradas

Como a empresa entra nos dois caches:

1. Coluna `tenant_id` nas duas tabelas: no exato, chave primária `(tenant_id, cache_key)`; no semântico, `WHERE tenant_id = %s` antes de ordenar pela distância.
2. Empresa dentro do hash do cache exato (`sha256(tenant + pergunta)`), sem mudar a tabela; o semântico precisaria da coluna de qualquer forma.
3. Uma tabela de cada cache por empresa.
4. Desligar os caches.

## Decisão

Opção 1. A empresa entra nos dois caches pelo mesmo mecanismo, uma coluna `tenant_id`, e toda leitura e gravação recebe a empresa da requisição (`cache.get_exact`, `put_exact`, `get_semantic`, `put_semantic`). No semântico, o filtro vem antes da ordenação por distância, como na busca de trechos: o vizinho mais próximo é procurado só entre as respostas da mesma empresa.

- A opção 2 deixaria dois mecanismos diferentes para a mesma regra e a empresa invisível no cache exato.
- A opção 3 exige criar tabelas a cada empresa nova, com o nome montado a partir de um valor que chega por header.
- A opção 4 é proibida pelas restrições do enunciado e reabre o custo do INC-04.

O `tenant_id` vem do header `X-Tenant-Id`, que a borda (`edge/`) define a partir do token; a aplicação só é alcançável pela borda no compose. Autenticação real está fora do escopo do enunciado.

Em aberto, a decidir neste mesmo ADR: o que fazer com as respostas sobre a situação do próprio colaborador ([INC-02](../incidents/INC-02.md)).

## Consequências

- Melhor: uma resposta gerada para uma empresa nunca é servida a outra, por nenhum dos dois caches.
- Melhor: o cache continua valendo dentro da empresa; a segunda pergunta de política de outro colaborador não chega ao provider.
- Melhor: a empresa fica explícita nas linhas do cache, o que permite invalidar por empresa.
- Pior: uma pergunta igual feita por duas empresas gera duas chamadas ao modelo (é o comportamento correto, porque as respostas são diferentes).
- Pior: o schema mudou; um volume criado pela versão anterior precisa ser recriado (`docker compose down -v`).
- Passa a ser necessário: qualquer cache novo de resposta leva a empresa na chave.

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

Itens da suíte: `inc01-vr-boreal-depois-da-estrela-exato`, `inc01-vr-boreal-depois-da-estrela-semantico` (empresas diferentes) e `reg-cache-politica-mesma-empresa-exato`, `reg-cache-politica-mesma-empresa-semantico` (o cache continua valendo dentro da empresa).
