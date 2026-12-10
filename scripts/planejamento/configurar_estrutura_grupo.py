"""Configure a estrutura do Grupo Supperfrigo em um tenant e exercício explícitos."""

import argparse
import sys
from pathlib import Path


EQUIPE_GIIRO = ("Mory", "Ederaldo Jr.")
ESTRUTURA = (
    ("Giiro", ("Giiro S/A", "Giiro (demonstração)"), (
        ("Giiro TRA", ("Giiro S/A TRA", "Giiro S/A - TRA"), ("Ederaldo",)),
        ("Giiro VGA", ("Giiro S/A VGA", "Giiro S/A - VGA"), ("Ederaldo",)),
        ("Giiro APG", ("Giiro S/A APG", "Giiro S/A - APG"), EQUIPE_GIIRO),
        ("Giiro RVE", ("Giiro S/A RVE", "Giiro S/A - RVE"), EQUIPE_GIIRO),
        ("Giiro IMP", ("Giiro S/A IMP", "Giiro S/A - IMP"), EQUIPE_GIIRO),
        ("Giiro UBR", ("Giiro S/A UBR", "Giiro S/A - UBR"), EQUIPE_GIIRO),
    )),
    ("Carrellii", ("Carrelli", "Carrelli (demonstração)"), (
        ("Carrellii APG", ("Carrellii - APG",), ("Ailisson",)),
        ("Carrellii VGA", ("Carrellii - VGA", "Carrellii MT"), ("Ailisson",)),
    )),
    ("Supperfrigo", ("Supperfrigo (demonstração)",), (
        ("Supperfrigo Comercial", (), ("Raisa",)),
        ("Supperfrigo Rede", (), ("Jorge",)),
    )),
    ("Giiro Pnneus", ("Giiro Pneus", "Pneus", "Giiro Pneus (demonstração)"), (
        ("Giiro Pneus", ("Giiro Pnneus TRA", "Giiro Pneus · Matriz"), ("Rosangela",)),
    )),
    ("Corporativo", (), (
        ("Recursos Humanos", ("RH",), ("Isa",)),
        ("TI", ("Departamento de TI",), ("Jesiel",)),
        ("CD", (), ("Erik",)),
        ("Financeiro", (), ()),
    )),
)


def unique_scope(rows, description):
    if len(rows) > 1:
        ids = ", ".join(str(row["escopo_id"]) for row in rows)
        raise ValueError(f"{description} tem mais de um escopo ({ids}). Revise os vínculos antes de continuar.")
    return rows[0] if rows else None


def configure(cur, tenant, actor, year):
    # Serialize runs of this migration for the same tenant.
    cur.execute("SELECT id FROM tenant WHERE id=%s AND ativo=1 FOR UPDATE", (tenant,))
    if not cur.fetchone():
        raise ValueError("Tenant ativo não encontrado.")
    cur.execute("""SELECT 1 FROM usuarios u JOIN perfil p ON p.id=u.perfil_id
                   WHERE u.id=%s AND u.ativo=1 AND (
                       p.tenant_id=%s OR EXISTS (SELECT 1 FROM usuario_tenant ut
                           WHERE ut.usuario_id=u.id AND ut.tenant_id=%s AND ut.ativo=1)
                   )""", (actor, tenant, tenant))
    if not cur.fetchone():
        raise ValueError("Usuário ativo não encontrado no tenant.")

    cur.execute("SELECT * FROM pln_escopo WHERE tenant_id=%s ORDER BY escopo_id FOR UPDATE", (tenant,))
    existing = cur.fetchall()
    active = set()

    def save_scope(name, kind, parent, row=None):
        if row is None:
            cur.execute("""INSERT INTO pln_escopo (tenant_id,pai_escopo_id,tipo,nome,criado_por)
                           VALUES (%s,%s,%s,%s,%s)""", (tenant, parent, kind, name, actor))
            scope_id = cur.lastrowid
            print(f"  Criar {kind} {name}")
        else:
            scope_id = row["escopo_id"]
            cur.execute("""UPDATE pln_escopo SET pai_escopo_id=%s,tipo=%s,nome=%s,ativo=1
                           WHERE tenant_id=%s AND escopo_id=%s""", (parent, kind, name, tenant, scope_id))
            if row["nome"] != name or row["tipo"] != kind or row["pai_escopo_id"] != parent or not row["ativo"]:
                print(f"  Atualizar escopo {scope_id} de {row['nome']} para {name}")
        active.add(scope_id)
        return scope_id

    def match(parent, kind, name, aliases):
        names = {value.casefold() for value in (name, *aliases)}
        return unique_scope([row for row in existing if row["pai_escopo_id"] == parent
                             and row["tipo"] == kind and row["nome"].casefold() in names], name)

    group_row = unique_scope([row for row in existing if row["tipo"] == "grupo"], "Grupo")
    group = save_scope("Grupo Supperfrigo", "grupo", None, group_row)
    legacy_ti = unique_scope([row for row in existing if row["tipo"] == "corporativo"
                              and row["nome"].casefold() in {
                                  "corporativo", "ti", "departamento de ti",
                                  "departamento de ti · corporativo (demonstração)"
                              } and row["ativo"]], "TI legado")

    company_ids = {}
    for company, alternatives, units in ESTRUTURA:
        company_id = save_scope(company, "empresa", group, match(group, "empresa", company, alternatives))
        company_ids[company] = company_id
        for name, aliases, responsible in units:
            row = match(company_id, "filial", name, aliases)
            if name == "TI" and row is None:
                row = legacy_ti
            unit = save_scope(name, "filial", company_id, row)
            if name == "TI":
                ti_scope = unit
            cur.execute("DELETE FROM pln_escopo_responsavel WHERE escopo_id=%s", (unit,))
            if responsible:
                cur.executemany("""INSERT INTO pln_escopo_responsavel (escopo_id,responsavel_nome)
                                   VALUES (%s,%s)""", [(unit, person) for person in responsible])

    cur.execute("""SELECT planejamento_id,escopo_id,ano,titulo FROM pln_planejamento
                   WHERE tenant_id=%s AND escopo_id IN (%s,%s) ORDER BY ano FOR UPDATE""",
                (tenant, company_ids["Supperfrigo"], ti_scope))
    plans = cur.fetchall()
    ti_plans = {plan["ano"]: plan for plan in plans if plan["escopo_id"] == ti_scope}
    for plan in plans:
        title = plan["titulo"].casefold()
        if plan["escopo_id"] != company_ids["Supperfrigo"] or not any(
            token in title for token in (" de ti ", " de tecnologia da informação", "departamento de ti")
        ):
            continue
        conflict = ti_plans.get(plan["ano"])
        if conflict:
            archive_name = f"TI (legado {plan['ano']})"
            archive = match(company_ids["Corporativo"], "filial", archive_name, ())
            archive_scope = save_scope(archive_name, "filial", company_ids["Corporativo"], archive)
            active.remove(archive_scope)
            cur.execute("UPDATE pln_escopo SET ativo=0 WHERE escopo_id=%s", (archive_scope,))
            cur.execute("UPDATE pln_planejamento SET escopo_id=%s WHERE planejamento_id=%s",
                        (archive_scope, conflict["planejamento_id"]))
            print(f"  Arquivar ciclo de TI {conflict['planejamento_id']} com seus registros")
        cur.execute("UPDATE pln_planejamento SET escopo_id=%s WHERE planejamento_id=%s",
                    (ti_scope, plan["planejamento_id"]))
        print(f"  Transferir ciclo {plan['planejamento_id']} de Supperfrigo para TI")

    for row in existing:
        if row["escopo_id"] not in active and row["ativo"]:
            cur.execute("UPDATE pln_escopo SET ativo=0 WHERE escopo_id=%s", (row["escopo_id"],))
            print(f"  Arquivar escopo {row['escopo_id']} ({row['nome']}) com seus registros")

    for scope in sorted(active):
        cur.execute("""INSERT INTO pln_planejamento (tenant_id,escopo_id,ano,titulo,criado_por)
                       SELECT e.tenant_id,e.escopo_id,%s,CONCAT('Planejamento ',%s,' — ',e.nome),%s
                         FROM pln_escopo e WHERE e.escopo_id=%s AND NOT EXISTS (
                             SELECT 1 FROM pln_planejamento p WHERE p.escopo_id=e.escopo_id AND p.ano=%s
                         )""", (year, year, actor, scope, year))
    print(f"  {len(active)} escopos ativos no exercício {year}")


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from database.planejamento import cursor

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", type=int, required=True)
    parser.add_argument("--actor-id", type=int, required=True)
    parser.add_argument("--ano", type=int, required=True, choices=range(2000, 2201), metavar="2000–2200")
    parser.add_argument("--aplicar", action="store_true", help="Confirmar as alterações em vez de simular.")
    args = parser.parse_args()
    with cursor() as (conn, cur):
        configure(cur, args.tenant_id, args.actor_id, args.ano)
        if args.aplicar:
            conn.commit()
            print("Estrutura gravada.")
        else:
            conn.rollback()
            print("Simulação concluída com rollback.")


if __name__ == "__main__":
    main()
