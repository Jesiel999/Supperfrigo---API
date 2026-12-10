from pathlib import Path
import os
import mysql.connector
from dotenv import dotenv_values

def main():
    if os.environ['DB_NAME'] != 'coruja_bi_test':
        raise RuntimeError('Requer banco de teste')
    tenant = int(dotenv_values(Path(__file__).with_name('.env.demo'))['DEMO_TENANT_ID'])
    con = mysql.connector.connect(host=os.environ['DB_HOST'],port=int(os.environ['DB_PORT']),database='coruja_bi_test',user=os.environ['DB_USER'],password=os.environ['DB_PASSWORD'])
    cur = con.cursor()
    cur.execute("SELECT id FROM tenant WHERE id=%s AND slug='demo-planejamento-local'",(tenant,))
    assert cur.fetchone()
    cur.execute("SHOW CREATE TABLE pln_escopo")
    if "'corporativo'" not in cur.fetchone()[1]:
        cur.execute("""ALTER TABLE pln_escopo DROP CONSTRAINT ck_pln_scope_entity,
          MODIFY tipo ENUM('grupo','empresa','filial','corporativo') NOT NULL,
          ADD CONSTRAINT ck_pln_scope_entity CHECK (
          (tipo='grupo' AND empresa_id IS NULL AND pai_escopo_id IS NULL) OR
          (tipo='corporativo' AND empresa_id IS NULL AND pai_escopo_id IS NOT NULL) OR
          (tipo IN ('empresa','filial') AND empresa_id IS NOT NULL AND pai_escopo_id IS NOT NULL))""")
    cur.execute("SELECT escopo_id FROM pln_escopo WHERE tenant_id=%s AND tipo='grupo' FOR UPDATE",(tenant,))
    group, = cur.fetchall()
    group = group[0]
    cur.execute("SELECT id FROM usuarios WHERE username='demo-admin' AND perfil_id IN (SELECT id FROM perfil WHERE tenant_id=%s)",(tenant,))
    admin = cur.fetchone()[0]
    cur.execute("UPDATE pln_escopo SET nome='Grupo Supperfrigo' WHERE escopo_id=%s",(group,))
    for old,new in [('Giiro','Giiro S/A'),('Carrelli','Carrelli'),('Supperfrigo','Supperfrigo'),('Giiro Pneus','Pneus')]:
        cur.execute("UPDATE pln_escopo SET nome=%s WHERE pai_escopo_id=%s AND tipo='empresa' AND nome=%s",(new,group,old+' (demonstração)'))
    roster = [
        ("Giiro S/A", "GIIRO", ["GIIRO S/A " + code for code in "RVE VGA APG UBR TRA BSB IMP".split()]),
        ("Carrelli", "CARRELLII", ["CARRELLII APG", "CARRELLII MT"]),
        ("Supperfrigo", "SUPPERFRIGO", ["SUPPERFRIGO SC"]),
        ("Pneus", "GIIRO PNNEUS", ["GIIRO PNNEUS TRA"]),
    ]
    for previous, company, branches in roster:
        cur.execute("SELECT escopo_id FROM pln_escopo WHERE pai_escopo_id=%s AND tipo='empresa' AND nome IN (%s,%s)", (group, previous, company))
        (company_id,), = cur.fetchall()
        cur.execute("UPDATE pln_escopo SET nome=%s WHERE escopo_id=%s", (company, company_id))
        cur.execute("UPDATE pln_planejamento SET titulo=%s WHERE escopo_id=%s AND ano=2027 AND titulo=%s", ("Planejamento 2027 — "+company, company_id, "Planejamento 2027 — "+previous))
        cur.execute("SELECT nome,escopo_id FROM pln_escopo WHERE pai_escopo_id=%s AND tipo='filial'", (company_id,))
        existing = dict(cur.fetchall())
        for name in branches:
            if name in existing:
                cur.execute("UPDATE pln_escopo SET ativo=1 WHERE escopo_id=%s", (existing[name],))
                continue
            cur.execute("SELECT COALESCE(MAX(codigo_empresa),0)+1 FROM slv_empresa")
            code = cur.fetchone()[0]
            cur.execute("INSERT INTO slv_empresa(codigo_empresa,nome_empresa,razao_social,nome_fantasia) VALUES(%s,%s,%s,%s)", (code,name,name,name))
            cur.execute("INSERT INTO pln_escopo(tenant_id,pai_escopo_id,tipo,empresa_id,nome,criado_por) VALUES(%s,%s,'filial',%s,%s,%s)", (tenant,company_id,code,name,admin))
        for name, scope_id in existing.items():
            if name not in branches:
                cur.execute("UPDATE pln_escopo SET ativo=0 WHERE escopo_id=%s", (scope_id,))
    cur.execute("SELECT escopo_id FROM pln_escopo WHERE pai_escopo_id=%s AND tipo='corporativo'",(group,))
    if not cur.fetchone():
        cur.execute("INSERT INTO pln_escopo(tenant_id,pai_escopo_id,tipo,nome,criado_por) VALUES(%s,%s,'corporativo','Corporativo',%s)",(tenant,group,admin))
    cur.execute("""INSERT INTO pln_planejamento(tenant_id,escopo_id,ano,titulo,criado_por)
      SELECT e.tenant_id,e.escopo_id,2027,CONCAT('Planejamento 2027 — ',e.nome),%s FROM pln_escopo e
      WHERE e.tenant_id=%s AND e.ativo=1 AND e.tipo IN ('grupo','empresa','filial','corporativo')
      AND NOT EXISTS(SELECT 1 FROM pln_planejamento p WHERE p.escopo_id=e.escopo_id AND ano=2027)""",(admin,tenant))
    con.commit()
    print('Ciclos criados:',cur.rowcount)
    con.close()

if __name__=='__main__':
    main()
