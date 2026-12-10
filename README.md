# API do CORUJA

O serviço principal é iniciado a partir desta pasta com `python -m uvicorn app:app`, usando a configuração de banco e autenticação do CORUJA.

## Planejamento Anual

- `routers/planejamento_router.py` publica o módulo sob `/planejamento`.
- `routers/schemas/planejamento.py` define os modelos de entrada.
- `auth/planejamento.py` aplica os vínculos de acesso por escopo do tenant autenticado.
- `database/planejamento.py` usa a conexão MySQL compartilhada pela aplicação.
- `scripts/planejamento/` reúne a configuração da hierarquia, a carga local e as ferramentas da demonstração.

Capas, anexos e cópias locais ficam em `storage/planejamento/`. O ambiente local do CORUJA usa `storage/planejamento-local/`. É possível configurar um caminho próprio com `CORUJA_PLANEJAMENTO_STORAGE`.

Os scripts SQL ficam em [BD/database/planejamento](../BD/database/planejamento). A interface principal fica no [DASH](../DASH).
