from __future__ import annotations

import os
import re
import secrets
from decimal import Decimal
from pathlib import Path

import mysql.connector
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT.parents[1] / ".env")


def main() -> None:
    if os.getenv("DB_NAME") != "coruja_bi_test":
        raise SystemExit("Safety stop: DB_NAME must be coruja_bi_test")

    db = mysql.connector.connect(
        host=os.environ["DB_HOST"], port=int(os.environ.get("DB_PORT", "3309")),
        user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
        database="coruja_bi_test", charset="utf8mb4", autocommit=False,
    )
    cur = db.cursor(dictionary=True)
    try:
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name LIKE 'pln_%'")
        present = {row["table_name"] for row in cur.fetchall()}
        if not present:
            sql = (ROOT.parents[2] / "BD" / "database" / "planejamento" / "001_planejamento.sql").read_text(encoding="utf-8")
            sql = re.sub(r"(?m)^\s*--.*(?:\n|$)", "", sql)
            for statement in sql.split(";"):
                if statement.strip():
                    cur.execute(statement)
        elif len(present) < 14:
            raise RuntimeError(f"Partial pln_ schema detected ({len(present)} tables); inspect before continuing")

        cur.execute("SELECT id FROM tenant WHERE slug='demo-planejamento-local'")
        row = cur.fetchone()
        if row:
            raise RuntimeError("Demo tenant already exists; refusing to duplicate seed records")

        cur.execute("INSERT INTO tenant (nome,slug,ativo) VALUES (%s,%s,1)",
                    ("Grupo Demonstração Planejamento", "demo-planejamento-local"))
        tenant_id = cur.lastrowid

        cur.execute("SELECT COALESCE(MAX(codigo_empresa),990000)+1 AS next_code FROM slv_empresa")
        code = cur.fetchone()["next_code"]
        companies = [
            ("Giiro (demonstração)", [("Giiro · Filial Centro", "giiro_centro"), ("Giiro · Filial Norte", "giiro_norte")]),
            ("Supperfrigo (demonstração)", [("Supperfrigo · Filial 1", "supper_1"), ("Supperfrigo · Filial 2", "supper_2")]),
            ("Carrelli (demonstração)", [("Carrelli · Filial 1", "carrelli_1"), ("Carrelli · Filial 2", "carrelli_2")]),
            ("Giiro Pneus (demonstração)", [("Giiro Pneus · Matriz", "pneus_1")]),
        ]
        entity_ids: dict[str, int] = {}
        for company_name, branches in companies:
            company_code = code
            code += 1
            cur.execute("INSERT INTO slv_empresa (codigo_empresa,nome_empresa,razao_social,nome_fantasia) VALUES (%s,%s,%s,%s)",
                        (company_code, company_name, company_name, company_name))
            entity_ids[company_name] = company_code
            for branch_name, key in branches:
                branch_code = code
                code += 1
                cur.execute("INSERT INTO slv_empresa (codigo_empresa,nome_empresa,razao_social,nome_fantasia) VALUES (%s,%s,%s,%s)",
                            (branch_code, branch_name, branch_name, branch_name))
                entity_ids[key] = branch_code

        cur.execute("INSERT INTO perfil (tenant_id,nome,descricao,cor,ativo,is_admin) VALUES (%s,'Demo Administrador','Administrador local de demonstração','#416a4c',1,1)", (tenant_id,))
        admin_profile = cur.lastrowid
        cur.execute("INSERT INTO perfil (tenant_id,nome,descricao,cor,ativo,is_admin) VALUES (%s,'Demo Supervisor','Supervisor restrito a uma filial','#627d9a',1,0)", (tenant_id,))
        supervisor_profile = cur.lastrowid

        password = secrets.token_urlsafe(15)
        cur.execute("INSERT INTO usuarios (username,nome,email,hashed_password,perfil_id,ativo) VALUES (%s,%s,%s,%s,%s,1)",
                    ("demo-admin", "Admin Demonstração", "demo-admin@local.test", "demo-login-local-only", admin_profile))
        admin_id = cur.lastrowid
        cur.execute("INSERT INTO usuarios (username,nome,email,hashed_password,perfil_id,ativo) VALUES (%s,%s,%s,%s,%s,1)",
                    ("demo-supervisor", "Supervisora Giiro Centro", "demo-supervisor@local.test", "demo-login-local-only", supervisor_profile))
        supervisor_id = cur.lastrowid
        cur.execute("INSERT INTO usuario_tenant (usuario_id,tenant_id,perfil_id,ativo) VALUES (%s,%s,%s,1)", (admin_id,tenant_id,admin_profile))
        cur.execute("INSERT INTO usuario_tenant (usuario_id,tenant_id,perfil_id,ativo) VALUES (%s,%s,%s,1)", (supervisor_id,tenant_id,supervisor_profile))

        cur.execute("INSERT INTO pln_escopo (tenant_id,tipo,nome,criado_por) VALUES (%s,'grupo','Grupo Empresarial · Demonstração',%s)", (tenant_id,admin_id))
        group_scope = cur.lastrowid
        company_scope_ids: dict[str, int] = {}
        branch_scope_ids: dict[str, int] = {}
        for company_name, branches in companies:
            cur.execute("INSERT INTO pln_escopo (tenant_id,pai_escopo_id,tipo,empresa_id,nome,criado_por) VALUES (%s,%s,'empresa',%s,%s,%s)",
                        (tenant_id,group_scope,entity_ids[company_name],company_name,admin_id))
            company_scope = cur.lastrowid
            company_scope_ids[company_name] = company_scope
            for branch_name, key in branches:
                cur.execute("INSERT INTO pln_escopo (tenant_id,pai_escopo_id,tipo,empresa_id,nome,criado_por) VALUES (%s,%s,'filial',%s,%s,%s)",
                            (tenant_id,company_scope,entity_ids[key],branch_name,admin_id))
                branch_scope_ids[key] = cur.lastrowid
        # Department-level 2027 TI plan is modeled as its own writable scope.
        demo_company = next(name for name in company_scope_ids if name.startswith("Supperfrigo"))
        cur.execute("INSERT INTO pln_escopo (tenant_id,pai_escopo_id,tipo,nome,criado_por) VALUES (%s,%s,'corporativo',%s,%s)",
                    (tenant_id,company_scope_ids[demo_company],"Departamento de TI · Corporativo (demonstração)",admin_id))
        ti_scope = cur.lastrowid
        cur.execute("INSERT INTO pln_usuario_escopo (usuario_id,escopo_id,pode_editar,criado_por) VALUES (%s,%s,1,%s)",
                    (admin_id,ti_scope,admin_id))
        demo_branch_scope = branch_scope_ids["giiro_centro"]
        cur.execute("INSERT INTO pln_usuario_escopo (usuario_id,escopo_id,pode_editar,criado_por) VALUES (%s,%s,1,%s)",
                    (supervisor_id,demo_branch_scope,admin_id))

        def plan(scope_id: int, title: str) -> int:
            cur.execute("INSERT INTO pln_planejamento (tenant_id,escopo_id,ano,titulo,status,criado_por) VALUES (%s,%s,2026,%s,'aprovado',%s)",
                        (tenant_id,scope_id,title,admin_id))
            return cur.lastrowid

        group_plan = plan(group_scope,"Plano consolidado do Grupo · 2026")
        branch_plan = plan(demo_branch_scope,"Plano Giiro · Filial Centro · 2026")
        cur.execute("INSERT INTO pln_retrospectiva (planejamento_id,tipo,descricao,indicador,valor,unidade,criado_por) VALUES (%s,'sucesso','Receita de serviços cresceu no segundo semestre; a expansão veio do aumento de conversão da oficina.','Receita de serviços',2180000,'BRL',%s)", (branch_plan,admin_id))
        cur.execute("INSERT INTO pln_retrospectiva (planejamento_id,tipo,descricao,criado_por) VALUES (%s,'falha','A disponibilidade de peças aumentou o prazo médio de conclusão das ordens.',%s)", (branch_plan,admin_id))
        cur.execute("INSERT INTO pln_swot (planejamento_id,quadrante,categoria,descricao,impacto,criado_por) VALUES (%s,'forca','Atendimento','Equipe técnica experiente e alta taxa de retorno de clientes.',4,%s)", (branch_plan,admin_id))
        cur.execute("INSERT INTO pln_swot (planejamento_id,quadrante,categoria,descricao,impacto,criado_por) VALUES (%s,'oportunidade','Mercado','Ampliar contratos de manutenção preventiva para frotas locais.',5,%s)", (branch_plan,admin_id))

        def add_target(plan_id: int, name: str, annual: Decimal, quarters: list[Decimal], actuals: list[Decimal | None]) -> int:
            cur.execute("INSERT INTO pln_meta (planejamento_id,nome,tipo,unidade,valor_anual,criado_por) VALUES (%s,%s,'receita','R$',%s,%s)",
                        (plan_id,name,annual,admin_id))
            target_id = cur.lastrowid
            for idx, target_value in enumerate(quarters,1):
                actual = actuals[idx-1]
                achieved = min(100,float(actual/target_value*100)) if actual is not None and target_value else 0
                cur.execute("INSERT INTO pln_meta_trimestre (meta_id,trimestre,valor_meta,valor_realizado,progresso_pct,criado_por) VALUES (%s,%s,%s,%s,%s,%s)",
                            (target_id,idx,target_value,actual,achieved,admin_id))
            return target_id

        group_target = add_target(group_plan,"Faturamento consolidado",Decimal("6000000"),[Decimal("1200000"),Decimal("1400000"),Decimal("1600000"),Decimal("1800000")],[Decimal("1250000"),Decimal("1350000"),None,None])
        branch_target = add_target(branch_plan,"Receita de serviços",Decimal("1200000"),[Decimal("250000"),Decimal("300000"),Decimal("320000"),Decimal("330000")],[Decimal("270000"),Decimal("280000"),None,None])

        def add_goal(plan_id: int, target_id: int, name: str, progress: Decimal) -> int:
            cur.execute("INSERT INTO pln_objetivo (planejamento_id,nome,descricao,peso,progresso_pct,status,criado_por) VALUES (%s,%s,%s,1,%s,'ativo',%s)",
                        (plan_id,name,"Aumentar resultado e previsibilidade operacional da unidade.",progress,admin_id))
            goal_id = cur.lastrowid
            cur.execute("INSERT INTO pln_objetivo_meta (objetivo_id,meta_id,peso_contribuicao) VALUES (%s,%s,1)",(goal_id,target_id))
            return goal_id

        group_goal = add_goal(group_plan,group_target,"Crescer receita recorrente do grupo",Decimal("61"))
        goal_id = add_goal(branch_plan,branch_target,"Aumentar conversão de serviços",Decimal("60"))
        for goal, values in ((group_goal,[100,82,48,0]),(goal_id,[100,86,53,20])):
            for quarter_no, pct in enumerate(values,1):
                cur.execute("INSERT INTO pln_objetivo_trimestre (objetivo_id,trimestre,descricao_entrega,progresso_pct,criado_por) VALUES (%s,%s,%s,%s,%s)",
                            (goal,quarter_no,f"Marco trimestral Q{quarter_no}",pct,admin_id))
        cur.execute("UPDATE pln_meta_trimestre mt JOIN pln_objetivo_meta om ON om.meta_id=mt.meta_id JOIN pln_objetivo_trimestre q ON q.objetivo_id=om.objetivo_id AND q.trimestre=mt.trimestre SET mt.progresso_objetivos_pct=q.progresso_pct WHERE om.objetivo_id IN (%s,%s)",(group_goal,goal_id))

        cur.execute("INSERT INTO pln_kpi (objetivo_id,nome,unidade,periodicidade,direcao,valor_meta,valor_atual,progresso_pct,peso,origem_progresso,criado_por) VALUES (%s,'Ordens concluídas no prazo','%', 'mensal','maior_melhor',90,54,60,1,'execucao',%s)",(goal_id,admin_id))
        kpi_id=cur.lastrowid
        cur.execute("INSERT INTO pln_acao_5w2h (objetivo_id,kpi_id,o_que,por_que,onde,quando_inicio,quando_fim,responsavel_texto,como,custo_previsto,custo_realizado,despesa_prevista,despesa_realizada,progresso_pct,status,criado_por) VALUES (%s,%s,'Reduzir retrabalho e cumprir prazo das OS','Melhorar a experiência do cliente e elevar conversão','Oficina Giiro · Filial Centro','2026-01-01','2026-12-31','Supervisora de Pós-venda','Revisar agenda diariamente, priorizar peças críticas e acompanhar a fila de serviços',45000,11500,18000,6700,50,'em_andamento',%s)",(goal_id,kpi_id,admin_id))
        action_id=cur.lastrowid
        tasks=[("Mapear causas de atraso e criar fila de prioridade",100,"concluida"),("Implantar reunião diária de capacidade",60,"em_andamento"),("Revisar fornecedores das peças críticas",20,"em_andamento")]
        for order,(name,pct,status) in enumerate(tasks,1):
            cur.execute("INSERT INTO pln_tarefa (acao_id,nome,ordem,status,progresso_pct,criado_por) VALUES (%s,%s,%s,%s,%s,%s)",(action_id,name,order,status,pct,admin_id))
        db.commit()

        env_file=ROOT / ".env.demo"
        env_file.write_text(f"DEMO_PASSWORD={password}\nDEMO_TENANT_ID={tenant_id}\n",encoding="utf-8")
        print("Demonstração criada no banco coruja_bi_test.")
        print(f"Tenant de demonstração: {tenant_id}")
        print("Usuário supervisor: demo-supervisor")
        print("Usuário administrador: demo-admin")
        print(f"Senha local: {password}")
    except Exception:
        db.rollback()
        raise
    finally:
        cur.close()
        db.close()


if __name__ == "__main__":
    main()
