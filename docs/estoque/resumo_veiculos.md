# API — resumo do estoque de veículos

## Rota

`GET /estoque_veiculos/resumo`

O router `routers.estoque_veiculos_router` declara `GET /resumo`, e `app.py` o registra com o prefixo `/estoque_veiculos`. O endpoint está implementado no código-fonte local.

## Filtros

- `id_empresa`: pode ser repetido para solicitar múltiplas empresas, por exemplo `?id_empresa=10&id_empresa=20`.
- `sem_empresas`: quando `true`, retorna um conjunto vazio.
- `busca`, `situacao`, `disponibilidade`, `modelo`, `ano`, `reservado`, `consignado`: filtros iguais aos da listagem.

A API aplica `tenant_id` do usuário autenticado e valida cada empresa solicitada contra a lista autorizada no backend.

## Resposta

O objeto contém:

- `totais`: quantidade, reservas, consignados, custo, valor potencial de venda, margem, permanência média, campos sem custo/preço e atualização mais recente.
- `por_situacao`, `por_disponibilidade`, `por_empresa` e `por_permanencia`: agrupamentos que alimentam gráficos e opções de filtro.

As consultas usam a view Gold `vw_bi_estoque_veiculos`. Falhas SQL são registradas no log da API e devolvidas como HTTP 503.

## Sintoma de rota ausente em produção

Se `/estoque_veiculos/atual` responde, mas `/estoque_veiculos/resumo` retorna HTTP 404 e não aparece no `/docs`, o processo que atende a API está executando uma versão antiga/diferente ou o proxy encaminha para outro serviço. Alterar apenas o DASH não adiciona uma rota ao FastAPI.

Procedimento de publicação e validação:

1. Construir a imagem do serviço **API** com o conteúdo atualizado do repositório `API`.
2. Recriar/reiniciar o container que publica a porta `8000` usando essa imagem.
3. Conferir `http://coruja.supperfrigo.com.br:8000/openapi.json` e confirmar a chave `/estoque_veiculos/resumo` com método `get` (e `/estoque/resumo` para peças).
4. Conferir a resposta HTTP do endpoint autenticado com as mesmas query strings do frontend.
5. Se responder 503, consultar o log do `bi-api`; verificar a view `vw_bi_estoque_veiculos` e o schema Gold usado pelo serviço.

Não é necessário adicionar `tenant_id` à `slv_pessoa` nem executar migration de pessoas para publicar esta rota.

## Estado desta correção

- Código de rota já presente no checkout local.
- Router registrado em `API/app.py`.
- Não houve acesso nem publicação no servidor nesta sessão.
- A geração local de OpenAPI não pôde ser executada porque as variáveis `DB_HOST`, `DB_USER`, `DB_PASSWORD` e `DB_NAME` não estão disponíveis neste ambiente. Não foram solicitadas nem exibidas credenciais.
