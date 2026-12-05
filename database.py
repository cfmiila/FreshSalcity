import os
import threading
import time

import bcrypt
import psycopg2
import psycopg2.extras
from psycopg2 import extensions
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))


# ---------------------------------------------------------------------------
# Pool de conexões
# Abrir uma conexão com o Supabase (TLS + autenticação) custa segundos; reaproveitar
# conexões abertas deixa cada página bem mais rápida.
# ---------------------------------------------------------------------------
POOL_MAX = int(os.getenv('DB_POOL_MAX', '5'))
VERIFICAR_APOS_SEGUNDOS = 60  # conexões ociosas há mais tempo são testadas antes do uso

_pool = None
_pool_pid = None
_pool_lock = threading.Lock()
_ultimo_uso = {}


def _url_banco():
    url = os.environ.get('DATABASE_URL')
    if not url:
        raise RuntimeError('DATABASE_URL não configurada. Copie .env.example para .env e preencha.')
    return url


def _nova_conexao_kwargs():
    # keepalives: o pooler do Supabase pode derrubar conexões ociosas; isso ajuda a detectar
    return dict(cursor_factory=psycopg2.extras.DictCursor,
                keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3)


class _Pool:
    """Pool simples: abre conexões sob demanda, guarda as devolvidas para reuso
    e nunca passa de `maximo` conexões (livres + em uso).
    (O ThreadedConnectionPool do psycopg2 fecha toda conexão devolvida além de `minconn`,
    e `minconn` alto abriria todas as conexões de uma vez no startup.)"""

    def __init__(self, maximo):
        self.maximo = maximo
        self.livres = []
        self.em_uso = 0
        self.lock = threading.Lock()

    def pegar(self):
        """Devolve uma conexão, ou None se o limite foi atingido."""
        with self.lock:
            if self.livres:
                self.em_uso += 1
                return self.livres.pop()
            if self.em_uso >= self.maximo:
                return None
            self.em_uso += 1
        try:
            return psycopg2.connect(_url_banco(), **_nova_conexao_kwargs())
        except Exception:
            with self.lock:
                self.em_uso -= 1
            raise

    def devolver(self, conn, descartar=False):
        with self.lock:
            self.em_uso -= 1
            if not descartar and not conn.closed:
                self.livres.append(conn)
                return
        _ultimo_uso.pop(id(conn), None)
        try:
            conn.close()
        except Exception:
            pass


def _obter_pool():
    """Um pool por processo (o gunicorn cria processos separados; sockets não podem ser compartilhados)."""
    global _pool, _pool_pid
    pid = os.getpid()
    if _pool is None or _pool_pid != pid:
        with _pool_lock:
            if _pool is None or _pool_pid != pid:
                _pool = _Pool(POOL_MAX)
                _pool_pid = pid
                _ultimo_uso.clear()
    return _pool


def _conexao_viva(conn):
    if conn.closed:
        return False
    ultimo = _ultimo_uso.get(id(conn))
    if ultimo is None or time.monotonic() - ultimo < VERIFICAR_APOS_SEGUNDOS:
        return True
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1')
        conn.rollback()
        return True
    except psycopg2.Error:
        return False


class Conexao:
    """Conexão PostgreSQL com a mesma interface que o app usava no SQLite:
    db.execute(sql, params).fetchone() / .fetchall(), db.commit(), db.rollback(), db.close().
    As linhas são DictRow: acessíveis por nome (row['id']) e por índice (row[0]).
    close() devolve a conexão ao pool em vez de fechá-la. Também funciona como `with`."""

    def __init__(self):
        self._avulsa = False
        p = _obter_pool()
        while True:
            conn = p.pegar()
            if conn is None:
                # Pool esgotado: não derruba a requisição, abre uma conexão avulsa
                self.conn = psycopg2.connect(_url_banco(), **_nova_conexao_kwargs())
                self._avulsa = True
                return
            if _conexao_viva(conn):
                self.conn = conn
                return
            p.devolver(conn, descartar=True)  # morta: descarta e tenta a próxima (ou abre nova)

    def execute(self, sql, params=None):
        cur = self.conn.cursor()
        cur.execute(sql, params or None)
        return cur

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        conn, self.conn = self.conn, None
        if conn is None:
            return
        if self._avulsa:
            conn.close()
            return
        p = _obter_pool()
        try:
            # Nunca devolve ao pool uma transação aberta (seguraria locks para a próxima requisição)
            if not conn.closed and conn.get_transaction_status() != extensions.TRANSACTION_STATUS_IDLE:
                conn.rollback()
        except psycopg2.Error:
            p.devolver(conn, descartar=True)
            return
        _ultimo_uso[id(conn)] = time.monotonic()
        p.devolver(conn)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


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
            numero_peca        TEXT NOT NULL,  -- único sem diferenciar maiúsculas (índice em migrar_pecas)
            categoria_id       INTEGER,
            descricao          TEXT,
            marca              TEXT NOT NULL,
            cor                TEXT NOT NULL,
            tamanho            TEXT NOT NULL,
            estado_conservacao TEXT NOT NULL,
            preco_custo        DOUBLE PRECISION,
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

    # Ajustes da tabela pecas para bancos antigos (códigos alfanuméricos, campos opcionais)
    migrar_pecas(conn)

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


def migrar_pecas(conn):
    """Idempotente; não faz commit. Devolve a lista do que foi alterado.
    - numero_peca INTEGER -> TEXT (planilha usa A001, B023), preservando '12'
    - código único SEM diferenciar maiúsculas: 'a001' e 'A001' são a mesma peça
    - categoria_id e preco_custo opcionais (a importação não traz esses dados)"""
    feito = []
    colunas = {
        r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'pecas'"
        ).fetchall()
    }
    if colunas.get('numero_peca', ('text',))[0] != 'text':
        conn.execute("ALTER TABLE pecas ALTER COLUMN numero_peca TYPE TEXT USING numero_peca::text")
        feito.append('numero_peca -> TEXT')

    for coluna in ('categoria_id', 'preco_custo'):
        if colunas.get(coluna, (None, 'YES'))[1] == 'NO':
            conn.execute(f"ALTER TABLE pecas ALTER COLUMN {coluna} DROP NOT NULL")
            feito.append(f'{coluna} opcional')

    existe_indice = conn.execute(
        "SELECT 1 FROM pg_indexes WHERE schemaname = current_schema() AND indexname = 'pecas_numero_peca_lower_key'"
    ).fetchone()
    if not existe_indice:
        duplicados = conn.execute(
            "SELECT lower(numero_peca), array_agg(numero_peca) FROM pecas "
            "GROUP BY lower(numero_peca) HAVING count(*) > 1"
        ).fetchall()
        if duplicados:
            raise RuntimeError(
                'Não foi possível tornar os códigos insensíveis a maiúsculas: há códigos repetidos '
                'que só diferem em maiúsculas/minúsculas: ' + '; '.join(', '.join(d[1]) for d in duplicados)
            )
        conn.execute("CREATE UNIQUE INDEX pecas_numero_peca_lower_key ON pecas (lower(numero_peca))")
        feito.append('índice único lower(numero_peca)')
    if conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conrelid = 'pecas'::regclass AND conname = 'pecas_numero_peca_key'"
    ).fetchone():
        # restrição antiga (diferenciava maiúsculas); o índice acima a substitui
        conn.execute("ALTER TABLE pecas DROP CONSTRAINT pecas_numero_peca_key")
        feito.append('restrição antiga removida')
    return feito


def atualizar_cliente(id, nome, whatsapp, email, instagram=None):
    """instagram=None mantém o valor atual; '' apaga."""
    with get_db() as conn:
        conn.execute(
            "UPDATE clientes SET nome = %s, whatsapp = %s, email = %s, instagram = COALESCE(%s, instagram) WHERE id = %s",
            (nome, whatsapp, email, instagram, id)
        )
        conn.commit()


def atualizar_venda(venda_id, cliente_id, data_venda, tipo_frete, valor_frete, status_venda, observacoes):
    with get_db() as conn:
        conn.execute(
            "UPDATE vendas SET cliente_id=%s, data_venda=%s, tipo_frete=%s, valor_frete=%s, status_venda=%s, observacoes=%s WHERE id=%s",
            (cliente_id, data_venda, tipo_frete, valor_frete, status_venda, observacoes, venda_id)
        )
        conn.commit()


def buscar_venda_por_id(venda_id):
    """Busca uma venda específica pelo ID."""
    with get_db() as conn:
        return conn.execute("SELECT * FROM vendas WHERE id = %s", (venda_id,)).fetchone()


def deletar_cliente(id):
    with get_db() as conn:
        conn.execute("UPDATE vendas SET cliente_id = NULL WHERE cliente_id = %s", (id,))
        conn.execute("DELETE FROM clientes WHERE id = %s", (id,))
        conn.commit()


def deletar_peca(id):
    with get_db() as conn:
        conn.execute("DELETE FROM pecas WHERE id = %s", (id,))
        conn.commit()


if __name__ == '__main__':
    init_db()
