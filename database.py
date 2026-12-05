import os

import bcrypt
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))


class Conexao:
    """Conexão PostgreSQL com a mesma interface que o app usava no SQLite:
    db.execute(sql, params).fetchone() / .fetchall(), db.commit(), db.rollback(), db.close().
    As linhas são DictRow: acessíveis por nome (row['id']) e por índice (row[0])."""

    def __init__(self):
        url = os.environ.get('DATABASE_URL')
        if not url:
            raise RuntimeError('DATABASE_URL não configurada. Copie .env.example para .env e preencha.')
        self.conn = psycopg2.connect(url, cursor_factory=psycopg2.extras.DictCursor)

    def execute(self, sql, params=None):
        cur = self.conn.cursor()
        cur.execute(sql, params or None)
        return cur

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


def conectar():
    return Conexao()


def get_db():
    return conectar()


def init_db():
    conn = get_db()

    conn.execute('''

        CREATE TABLE IF NOT EXISTS usuarios (
            id    SERIAL PRIMARY KEY,
            nome  TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            senha TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS categorias (
            id   SERIAL PRIMARY KEY,
            nome TEXT UNIQUE NOT NULL
        );

        CREATE TABLE IF NOT EXISTS pecas (
            id                 SERIAL PRIMARY KEY,
            numero_peca        INTEGER UNIQUE NOT NULL,
            categoria_id       INTEGER NOT NULL,
            descricao          TEXT,
            marca              TEXT NOT NULL,
            cor                TEXT NOT NULL,
            tamanho            TEXT NOT NULL,
            estado_conservacao TEXT NOT NULL,
            preco_custo        DOUBLE PRECISION NOT NULL,
            preco_venda        DOUBLE PRECISION NOT NULL,
            status             TEXT NOT NULL DEFAULT 'disponivel',
            foto               TEXT,
            observacoes        TEXT,
            data_entrada       DATE NOT NULL,
            data_venda         DATE,
            FOREIGN KEY (categoria_id) REFERENCES categorias(id)
        );

        CREATE TABLE IF NOT EXISTS clientes (
            id            SERIAL PRIMARY KEY,
            nome          TEXT NOT NULL,
            whatsapp      TEXT NOT NULL,
            email         TEXT,
            instagram     TEXT,
            data_cadastro DATE NOT NULL
        );

        CREATE TABLE IF NOT EXISTS vendas (
            id           SERIAL PRIMARY KEY,
            cliente_id   INTEGER,
            data_venda   DATE NOT NULL,
            tipo_frete   TEXT NOT NULL,
            valor_frete  DOUBLE PRECISION NOT NULL DEFAULT 0,
            status_venda TEXT NOT NULL DEFAULT 'pendente',
            observacoes  TEXT,
            FOREIGN KEY (cliente_id) REFERENCES clientes(id)
        );

        CREATE TABLE IF NOT EXISTS itens_venda (
            id            SERIAL PRIMARY KEY,
            venda_id      INTEGER NOT NULL,
            peca_id       INTEGER NOT NULL,
            preco_vendido DOUBLE PRECISION NOT NULL,
            FOREIGN KEY (venda_id) REFERENCES vendas(id),
            FOREIGN KEY (peca_id)  REFERENCES pecas(id)
        );

        CREATE TABLE IF NOT EXISTS trocas (
            id              SERIAL PRIMARY KEY,
            item_venda_id   INTEGER NOT NULL,
            data_devolucao  DATE NOT NULL,
            peca_nova_id    INTEGER,
            diferenca_valor DOUBLE PRECISION DEFAULT 0,
            observacoes     TEXT,
            FOREIGN KEY (item_venda_id) REFERENCES itens_venda(id),
            FOREIGN KEY (peca_nova_id)  REFERENCES pecas(id)
        );

        INSERT INTO categorias (nome) VALUES
            ('Vestidos'),
            ('Blusas'),
            ('Calças'),
            ('Saias'),
            ('Casacos'),
            ('Sapatos'),
            ('Acessórios'),
            ('Bermuda/Shorts'),
            ('Outros')
        ON CONFLICT (nome) DO NOTHING;

    ''')

    # Bancos criados antes da coluna instagram existir: adiciona sem perder dados
    conn.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS instagram TEXT")

    email = os.getenv('ADMIN_EMAIL', 'admin@freshsalcity.com')
    senha = os.getenv('ADMIN_SENHA', 'fresh2026').encode()
    senha_hash = bcrypt.hashpw(senha, bcrypt.gensalt()).decode()
    conn.execute(
        "INSERT INTO usuarios (nome, email, senha) VALUES (%s, %s, %s) ON CONFLICT (email) DO NOTHING",
        ('Fresh Sal City', email, senha_hash)
    )

    # --- ÁREA PÚBLICA, MODA CIRCULAR, 3C ---
    conn.execute('''
    CREATE TABLE IF NOT EXISTS desapegos (
        id SERIAL PRIMARY KEY,
        cliente_nome TEXT,
        cliente_whatsapp TEXT,
        cliente_instagram TEXT,
        descricao TEXT,
        categoria_id INTEGER,
        tamanho TEXT,
        estado_conservacao TEXT,
        preco_sugerido DOUBLE PRECISION,
        tipo_intent TEXT CHECK(tipo_intent IN ('venda','doacao')) DEFAULT 'doacao',
        foto TEXT,
        status TEXT CHECK(status IN ('em_analise','aprovado','recusado')) DEFAULT 'em_analise',
        data_envio DATE DEFAULT CURRENT_DATE,
        FOREIGN KEY (categoria_id) REFERENCES categorias(id)
    );
    ''')
    conn.execute('''
    CREATE TABLE IF NOT EXISTS comentarios_pecas (
        id SERIAL PRIMARY KEY,
        peca_id INTEGER,
        autor_nome TEXT,
        autor_contato TEXT,
        mensagem TEXT,
        resposta_admin TEXT,
        data_criacao DATE DEFAULT CURRENT_DATE,
        FOREIGN KEY (peca_id) REFERENCES pecas(id)
    );
    ''')
    conn.execute('''
    CREATE TABLE IF NOT EXISTS reservas_pecas (
        id SERIAL PRIMARY KEY,
        peca_id INTEGER,
        cliente_nome TEXT,
        cliente_whatsapp TEXT,
        status TEXT CHECK(status IN ('pendente','confirmada','cancelada')) DEFAULT 'pendente',
        data_reserva DATE DEFAULT CURRENT_DATE,
        FOREIGN KEY (peca_id) REFERENCES pecas(id)
    );
    ''')
    conn.commit()
    conn.close()
    print("Banco criado com sucesso!")


def atualizar_cliente(id, nome, whatsapp, email, instagram=None):
    """instagram=None mantém o valor atual; '' apaga."""
    conn = get_db()
    conn.execute(
        "UPDATE clientes SET nome = %s, whatsapp = %s, email = %s, instagram = COALESCE(%s, instagram) WHERE id = %s",
        (nome, whatsapp, email, instagram, id)
    )
    conn.commit()
    conn.close()


def migrar_db():
    """Remove categorias duplicadas e reatribui as peças para as categorias acentuadas."""
    conn = get_db()

    correcoes = [
        ('Calcas', 'Calças'),
        ('Acessorios', 'Acessórios')
    ]

    for antiga, nova in correcoes:

        res_antiga = conn.execute("SELECT id FROM categorias WHERE nome = %s", (antiga,)).fetchone()
        res_nova = conn.execute("SELECT id FROM categorias WHERE nome = %s", (nova,)).fetchone()

        if res_antiga and res_nova:
            id_antigo = res_antiga['id']
            id_novo = res_nova['id']
            conn.execute("UPDATE pecas SET categoria_id = %s WHERE categoria_id = %s", (id_novo, id_antigo))

            conn.execute("DELETE FROM categorias WHERE id = %s", (id_antigo,))

        elif res_antiga and not res_nova:

            conn.execute("UPDATE categorias SET nome = %s WHERE id = %s", (nova, res_antiga['id']))

    # Remove as categorias extras, mantendo apenas as desejadas
    categorias_desejadas = ['Calças', 'Saias', 'Acessórios', 'Blusas', 'Casacos']
    for row in conn.execute("SELECT id, nome FROM categorias").fetchall():
        if row['nome'] not in categorias_desejadas:
            # Reatribua peças com categoria que será removida para NULL ou uma categoria padrão, se desejado
            conn.execute("UPDATE pecas SET categoria_id = NULL WHERE categoria_id = %s", (row['id'],))
            conn.execute("DELETE FROM categorias WHERE id = %s", (row['id'],))
    conn.commit()
    conn.close()
    print("Limpeza de duplicadas realizada com sucesso!")


def atualizar_venda(venda_id, cliente_id, data_venda, tipo_frete, valor_frete, status_venda, observacoes):
    conn = get_db()
    conn.execute(
        "UPDATE vendas SET cliente_id=%s, data_venda=%s, tipo_frete=%s, valor_frete=%s, status_venda=%s, observacoes=%s WHERE id=%s",
        (cliente_id, data_venda, tipo_frete, valor_frete, status_venda, observacoes, venda_id)
    )
    conn.commit()
    conn.close()


def buscar_venda_por_id(venda_id):
    """Busca uma venda específica pelo ID."""
    conn = get_db()
    venda = conn.execute("SELECT * FROM vendas WHERE id = %s", (venda_id,)).fetchone()
    conn.close()
    return venda


def deletar_cliente(id):
    conn = get_db()
    conn.execute("UPDATE vendas SET cliente_id = NULL WHERE cliente_id = %s", (id,))
    conn.execute("DELETE FROM clientes WHERE id = %s", (id,))
    conn.commit()
    conn.close()


def deletar_peca(id):
    conn = get_db()
    try:
        conn.execute("DELETE FROM pecas WHERE id = %s", (id,))
        conn.commit()
    finally:
        conn.close()


if __name__ == '__main__':
    init_db()
    migrar_db()
