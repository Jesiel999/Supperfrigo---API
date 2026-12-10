# API do CORUJA

O serviço principal é iniciado a partir desta pasta com `python -m uvicorn app:app`, usando a configuração de banco e autenticação do CORUJA.

<<<<<<< HEAD
## Configuração do ambiente

No serviço de produção, configure `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER` e `DB_PASSWORD` com os dados do banco de destino. Configure também `SECRET_KEY` com a chave JWT do ambiente. As variáveis do processo têm prioridade sobre o arquivo `API/.env`.

`API/.env.example` lista as variáveis sem credenciais. O inicializador na raiz do projeto usa o banco local apenas para os processos que ele inicia.

=======
>>>>>>> 882a8d2a24f8f2bf4808a02dbb5b35f848723baf
## Planejamento Anual

- `routers/coruja/planejamento_router.py` publica o módulo sob `/planejamento`. Use `GET /planejamento/scopes` para unidades e responsáveis, `GET /planejamento/plans` para ciclos e `GET /planejamento/health` para verificar o serviço.
- `routers/schemas/planejamento.py` define os modelos de entrada.
- `auth/planejamento.py` aplica os vínculos de acesso por escopo do tenant autenticado.
- `database/planejamento.py` usa a conexão MySQL compartilhada pela aplicação.
<<<<<<< HEAD
- `scripts/planejamento/` reúne a configuração da hierarquia e as ferramentas da demonstração.
=======
- `scripts/planejamento/` reúne a configuração da hierarquia, a carga local e as ferramentas da demonstração.
>>>>>>> 882a8d2a24f8f2bf4808a02dbb5b35f848723baf

Capas, anexos e cópias locais ficam em `storage/planejamento/`. O ambiente local do CORUJA usa `storage/planejamento-local/`. É possível configurar um caminho próprio com `CORUJA_PLANEJAMENTO_STORAGE`.

Os scripts SQL ficam em [BD/database/planejamento](../BD/database/planejamento). A interface principal fica no [DASH](../DASH).
