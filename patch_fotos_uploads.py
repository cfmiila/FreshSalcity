import sqlite3

con = sqlite3.connect('freshsalcity.db')
cur = con.cursor()
cur.execute("SELECT id, foto FROM pecas WHERE foto LIKE 'uploads/uploads/%' or foto LIKE 'uploads//%' or foto LIKE '%uploads/uploads/%'")
rows = cur.fetchall()
corrigidos = 0

for row in rows:
    id_, foto = row
    if foto is None:
        continue
    # Corrige duplicidade
    foto_corrigida = foto
    while 'uploads/uploads/' in foto_corrigida:
        foto_corrigida = foto_corrigida.replace('uploads/uploads/','uploads/')
    while 'uploads//uploads/' in foto_corrigida:
        foto_corrigida = foto_corrigida.replace('uploads//uploads/','uploads/')
    while 'uploads//uploads/' in foto_corrigida:
        foto_corrigida = foto_corrigida.replace('uploads//uploads/','uploads/')
    while 'uploads//' in foto_corrigida:
        foto_corrigida = foto_corrigida.replace('uploads//','uploads/')
    if foto_corrigida != foto:
        print(f'Corrigido: {foto} -> {foto_corrigida}')
        cur.execute("UPDATE pecas SET foto=? WHERE id=?", (foto_corrigida, id_))
        corrigidos += 1

con.commit()
con.close()
print(f'Corrigidos {corrigidos} registros com duplicidade de uploads/.')