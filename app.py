import os
import uuid
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))

from datetime import date, datetime
from functools import wraps
from io import BytesIO
from flask import Flask, render_template, request, redirect, url_for, flash, send_from_directory

import bcrypt
import psycopg2
from flask import (
    Flask,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.utils import secure_filename


from database import init_db, conectar

app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY', 'freshsalcity-secret-dev')
app.config['UPLOAD_FOLDER'] = os.path.join(app.static_folder, 'fotos')
app.config['TAXA_LOCAL_SSA'] = os.getenv('TAXA_LOCAL_SSA', '30')
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)


def get_db():
    if 'db' not in g:
        g.db = conectar()
    return g.db


@app.teardown_appcontext
def close_db(e=None):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not session.get('usuario_id'):
            return redirect(url_for('login'))
        return func(*args, **kwargs)
    return wrapper


# --- Fotos: Supabase Storage em produção, pasta static/fotos como fallback local ---
# O disco do Render é apagado a cada deploy, então as fotos precisam ficar fora do servidor.
SUPABASE_URL = os.getenv('SUPABASE_URL', '').rstrip('/')
SUPABASE_SERVICE_KEY = os.getenv('SUPABASE_SERVICE_KEY', '')
SUPABASE_BUCKET = os.getenv('SUPABASE_BUCKET', 'fotos')
TIPOS_FOTO = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp'}


def storage_ativo():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_KEY)


def enviar_para_storage(conteudo, nome_arquivo, content_type):
    """Envia o arquivo ao bucket público e devolve a URL pública."""
    import urllib.request
    headers = {
        'apikey': SUPABASE_SERVICE_KEY,
        'Content-Type': content_type,
        'cache-control': 'max-age=31536000',  # nomes são únicos, então a foto nunca muda
        'x-upsert': 'false',
    }
    if not SUPABASE_SERVICE_KEY.startswith('sb_'):
        headers['Authorization'] = f'Bearer {SUPABASE_SERVICE_KEY}'  # chave legada (JWT service_role)
    req = urllib.request.Request(
        f'{SUPABASE_URL}/storage/v1/object/{SUPABASE_BUCKET}/{nome_arquivo}',
        data=conteudo, method='POST', headers=headers,
    )
    urllib.request.urlopen(req, timeout=30).close()
    return f'{SUPABASE_URL}/storage/v1/object/public/{SUPABASE_BUCKET}/{nome_arquivo}'


def salvar_foto(arquivo):
    if not arquivo or not arquivo.filename:
        return None
    extensao = os.path.splitext(secure_filename(arquivo.filename))[1].lower()
    if extensao not in TIPOS_FOTO:
        flash('Foto ignorada: use uma imagem .jpg, .png ou .webp.', 'error')
        return None
    nome_arquivo = f'{uuid.uuid4().hex}{extensao}'

    if not storage_ativo():
        arquivo.save(os.path.join(app.config['UPLOAD_FOLDER'], nome_arquivo))
        return f'/static/fotos/{nome_arquivo}'

    try:
        return enviar_para_storage(arquivo.read(), nome_arquivo, TIPOS_FOTO[extensao])
    except Exception as e:
        detalhe = e.read().decode(errors='replace')[:300] if hasattr(e, 'read') else str(e)
        app.logger.error('Falha ao enviar foto ao Supabase Storage: %s %s', e, detalhe)
        flash('A peça foi salva, mas a foto não pôde ser enviada. Tente anexá-la de novo editando a peça.', 'error')
        return None


def numero_peca_automatico(db):
    """Próximo código numérico livre. Códigos alfanuméricos (A001) não entram na conta."""
    ultimo = db.execute(
        r"SELECT COALESCE(MAX(numero_peca::bigint), 0) FROM pecas WHERE numero_peca ~ '^\d{1,18}$'"
    ).fetchone()[0]
    return str(int(ultimo) + 1)


# Ordem "natural" de códigos: prefixo de letras, depois tamanho, depois texto
# (2 antes de 10; A2 antes de A10; números puros antes de códigos com letras)
ORDEM_CODIGO = r"substring(numero_peca from '^\D*'), length(numero_peca), numero_peca"


def para_data(valor):
    """PostgreSQL devolve colunas DATE como date; formulários enviam 'AAAA-MM-DD'."""
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    return datetime.strptime(str(valor), '%Y-%m-%d').date()


def calcular_dias(data_valor):
    if not data_valor:
        return 0
    try:
        return (date.today() - para_data(data_valor)).days
    except ValueError:
        return 0


def formatar_moeda(valor):
    valor = float(valor or 0)
    return f'R$ {valor:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')


def valor_decimal(valor, padrao=0.0):
    try:
        texto = str(valor or '').strip().replace('R$', '').replace('.', '').replace(',', '.')
        return float(texto) if texto else padrao
    except (TypeError, ValueError):
        return padrao


def status_badge(status):
    mapeamento = {
        'disponivel': 'b-disponivel',
        'curadoria': 'b-curadoria',
        'desconto': 'b-desconto',
        'perda': 'b-perda',
        'vendida': 'b-vendida',
    }
    return mapeamento.get(status, 'b-disponivel')


app.jinja_env.globals['status_badge'] = status_badge
app.jinja_env.filters['moeda'] = formatar_moeda


@app.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('usuario_id'):
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        senha = request.form.get('senha', '')
        db = get_db()
        usuario = db.execute('SELECT * FROM usuarios WHERE email = %s', (email,)).fetchone()

        if usuario and bcrypt.checkpw(senha.encode('utf-8'), usuario['senha'].encode('utf-8')):
            session.clear()
            session['usuario_id'] = usuario['id']
            session['usuario_nome'] = usuario['nome']
            return redirect(url_for('dashboard'))

        flash('Email ou senha inválidos.', 'error')

    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


SENHA_TAMANHO_MINIMO = 6


@app.route('/alterar-senha', methods=['GET', 'POST'])
@login_required
def alterar_senha():
    if request.method == 'POST':
        senha_atual = request.form.get('senha_atual', '')
        nova_senha = request.form.get('nova_senha', '')
        confirmar_senha = request.form.get('confirmar_senha', '')

        db = get_db()
        usuario = db.execute('SELECT id, senha FROM usuarios WHERE id = %s', (session['usuario_id'],)).fetchone()
        if not usuario:
            session.clear()
            return redirect(url_for('login'))

        if not bcrypt.checkpw(senha_atual.encode('utf-8'), usuario['senha'].encode('utf-8')):
            flash('Senha atual incorreta.', 'error')
        elif nova_senha != confirmar_senha:
            flash('A nova senha e a confirmação não conferem.', 'error')
        elif len(nova_senha) < SENHA_TAMANHO_MINIMO:
            flash(f'A nova senha deve ter pelo menos {SENHA_TAMANHO_MINIMO} caracteres.', 'error')
        else:
            novo_hash = bcrypt.hashpw(nova_senha.encode('utf-8'), bcrypt.gensalt()).decode()
            db.execute('UPDATE usuarios SET senha = %s WHERE id = %s', (novo_hash, usuario['id']))
            db.commit()
            flash('Senha alterada com sucesso!', 'success')
            return redirect(url_for('alterar_senha'))

    return render_template('alterar_senha.html', tamanho_minimo=SENHA_TAMANHO_MINIMO)


@app.route('/')
@login_required
def dashboard():
    db = get_db()

    total_pecas = db.execute('SELECT COUNT(*) AS total FROM pecas').fetchone()['total']
    total_disponiveis = db.execute("SELECT COUNT(*) AS total FROM pecas WHERE status = 'disponivel'").fetchone()['total']
    total_vendidas = db.execute("SELECT COUNT(*) AS total FROM pecas WHERE status = 'vendida'").fetchone()['total']
    total_clientes = db.execute('SELECT COUNT(*) AS total FROM clientes').fetchone()['total']
    faturamento = db.execute('''
        SELECT 
          COALESCE(SUM(iv.preco_vendido), 0) + COALESCE(SUM(v.valor_frete), 0) AS total
        FROM vendas v
        JOIN itens_venda iv ON v.id = iv.venda_id
        WHERE v.status_venda != 'cancelada'
    ''').fetchone()['total']

    categorias = db.execute(
        """
        SELECT c.nome, COUNT(p.id) AS total
        FROM categorias c
        LEFT JOIN pecas p ON p.categoria_id = c.id
        GROUP BY c.id, c.nome
        ORDER BY total DESC, c.nome ASC
        LIMIT 8
        """
    ).fetchall()

    pecas_paradas = db.execute(
        """
        SELECT p.*, c.nome AS categoria
        FROM pecas p
        LEFT JOIN categorias c ON c.id = p.categoria_id
        WHERE p.status = 'disponivel' AND CURRENT_DATE - p.data_entrada > 60
        ORDER BY p.data_entrada ASC
        """
    ).fetchall()

    categoria_max = max((item['total'] for item in categorias), default=0)
    return render_template(
        'dashboard.html',
        total_pecas=total_pecas,
        total_disponiveis=total_disponiveis,
        total_vendidas=total_vendidas,
        total_clientes=total_clientes,
        faturamento=faturamento,
        categorias=categorias,
        categoria_max=categoria_max,
        pecas_paradas=pecas_paradas,
    )


@app.route('/estoque')
@login_required
def estoque():
    db = get_db()
    status_atual = request.args.get('status', '')
    busca = request.args.get('q', '').strip()

    query = '''
        SELECT p.*, c.nome AS categoria
        FROM pecas p
        LEFT JOIN categorias c ON c.id = p.categoria_id
        WHERE 1 = 1
    '''
    params = []

    if status_atual:
        query += ' AND p.status = %s'
        params.append(status_atual)

    if busca:
        termo = f'%{busca}%'
        query += ' AND (p.descricao ILIKE %s OR p.marca ILIKE %s OR CAST(p.numero_peca AS TEXT) ILIKE %s OR c.nome ILIKE %s)'
        params.extend([termo, termo, termo, termo])

    query += ' ORDER BY p.data_entrada DESC'
    pecas = db.execute(query, params).fetchall()
    alertas = [peca for peca in pecas if peca['status'] == 'disponivel' and calcular_dias(peca['data_entrada']) > 60]

    return render_template('estoque.html', pecas=pecas, alertas=alertas, status_atual=status_atual, busca=busca)


@app.route('/pecas/nova', methods=['GET', 'POST'])
@login_required
def peca_nova():
    db = get_db()
    categorias = db.execute('SELECT * FROM categorias ORDER BY nome').fetchall()

    if request.method == 'POST':
        numero = request.form.get('numero_peca', '').strip() or numero_peca_automatico(db)
        categoria_id = int(request.form['categoria_id']) if request.form.get('categoria_id') else None
        descricao = request.form.get('descricao', '').strip() or None
        marca = request.form.get('marca', '').strip()
        cor = request.form.get('cor', '').strip()
        tamanho = request.form.get('tamanho', '').strip()
        estado_conservacao = request.form.get('estado_conservacao', '').strip()
        preco_custo = valor_decimal(request.form.get('preco_custo'), None)  # vazio = não informado
        preco_venda = valor_decimal(request.form.get('preco_venda'))
        status = request.form.get('status', 'disponivel')
        observacoes = request.form.get('observacoes', '').strip()
        foto = salvar_foto(request.files.get('foto'))
        data_entrada = request.form.get('data_entrada') or date.today().isoformat()

        try:
            db.execute(
                '''
                INSERT INTO pecas (
                    numero_peca, categoria_id, descricao, marca, cor, tamanho,
                    estado_conservacao, preco_custo, preco_venda, status, foto,
                    observacoes, data_entrada
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ''',
                (
                    numero, categoria_id, descricao, marca, cor, tamanho,
                    estado_conservacao, preco_custo, preco_venda, status, foto,
                    observacoes, data_entrada,
                ),
            )
            db.commit()
        except (ValueError, TypeError, psycopg2.IntegrityError):
            db.rollback()
            flash('Confira os dados da peça. Já existe uma peça com esse código (A001 e a001 contam como o mesmo).', 'error')
            return render_template('peca_form.html', peca=None, categorias=categorias), 400
        return redirect(url_for('estoque'))

    return render_template('peca_form.html', peca=None, categorias=categorias)


@app.route('/pecas/editar/<int:peca_id>', methods=['GET', 'POST'])
@login_required
def peca_editar(peca_id):
    db = get_db()
    peca = db.execute('SELECT * FROM pecas WHERE id = %s', (peca_id,)).fetchone()
    if not peca:
        return redirect(url_for('estoque'))

    categorias = db.execute('SELECT * FROM categorias ORDER BY nome').fetchall()

    if request.method == 'POST':
        numero = request.form.get('numero_peca', '').strip() or peca['numero_peca']
        categoria_id = int(request.form['categoria_id']) if request.form.get('categoria_id') else None
        descricao = request.form.get('descricao', '').strip() or None
        marca = request.form.get('marca', '').strip()
        cor = request.form.get('cor', '').strip()
        tamanho = request.form.get('tamanho', '').strip()
        estado_conservacao = request.form.get('estado_conservacao', '').strip()
        preco_custo = valor_decimal(request.form.get('preco_custo'), None)  # vazio = não informado
        preco_venda = valor_decimal(request.form.get('preco_venda'))
        status = request.form.get('status', peca['status'])
        observacoes = request.form.get('observacoes', '').strip()
        foto_nova = salvar_foto(request.files.get('foto'))
        foto = foto_nova or peca['foto']

        try:
            db.execute(
                '''
                UPDATE pecas
                SET numero_peca = %s, categoria_id = %s, descricao = %s, marca = %s, cor = %s, tamanho = %s,
                    estado_conservacao = %s, preco_custo = %s, preco_venda = %s, status = %s, foto = %s,
                    observacoes = %s
                WHERE id = %s
                ''',
                (
                    numero, categoria_id, descricao, marca, cor, tamanho,
                    estado_conservacao, preco_custo, preco_venda, status, foto,
                    observacoes, peca_id,
                ),
            )
            db.commit()
        except (ValueError, TypeError, psycopg2.IntegrityError):
            db.rollback()
            flash('Confira os dados da peça. Já existe uma peça com esse código (A001 e a001 contam como o mesmo).', 'error')
            return render_template('peca_form.html', peca=peca, categorias=categorias), 400
        return redirect(url_for('estoque'))

    return render_template('peca_form.html', peca=peca, categorias=categorias)


@app.route('/clientes')
@login_required
def clientes():
    db = get_db()
    clientes_lista = db.execute(
        '''
        SELECT 
            c.*,
            COUNT(v.id) AS total_vendas,
            COALESCE(SUM(
                (SELECT COALESCE(SUM(iv.preco_vendido), 0) FROM itens_venda iv WHERE iv.venda_id = v.id) + COALESCE(v.valor_frete, 0)
            ), 0) AS gasto_total,
            MAX(v.data_venda) AS ultima_compra
        FROM clientes c
        LEFT JOIN vendas v ON c.id = v.cliente_id AND v.status_venda != 'cancelada'
        GROUP BY c.id
        ORDER BY c.nome ASC
        '''
    ).fetchall()
    return render_template('clientes.html', clientes=clientes_lista)


@app.route('/clientes/novo', methods=['GET', 'POST'])
@login_required
def cliente_novo():
    if request.method == 'POST':
        nome = request.form.get('nome', '').strip()
        whatsapp = request.form.get('whatsapp', '').strip()
        email = request.form.get('email', '').strip()
        instagram = request.form.get('instagram', '').strip()
        data_cadastro = request.form.get('data_cadastro') or date.today().isoformat()

        db = get_db()
        db.execute(
            'INSERT INTO clientes (nome, whatsapp, email, instagram, data_cadastro) VALUES (%s, %s, %s, %s, %s)',
            (nome, whatsapp, email, instagram, data_cadastro),
        )
        db.commit()
        return redirect(url_for('clientes'))

    return render_template('cliente_form.html', cliente=None, today=date.today().isoformat(), edicao=False)

@app.route('/clientes/deletar/<int:id>', methods=['POST'])
@login_required
def deletar_cliente_route(id):
    from database import deletar_cliente
    try:
        deletar_cliente(id)
        flash('Cliente excluído com sucesso!', 'success')
    except psycopg2.IntegrityError:
        flash('Não foi possível excluir o cliente pois ele possui registros vinculados.', 'error')
    return redirect(url_for('clientes'))

@app.route('/clientes/editar/<int:id>', methods=['GET', 'POST'])
@login_required
def cliente_editar(id):
    db = get_db()
    cliente = db.execute("SELECT * FROM clientes WHERE id = %s", (id,)).fetchone()
    if not cliente:
        flash('Cliente não encontrado.', 'error')
        return redirect(url_for('clientes'))
    if request.method == 'POST':
        nome = request.form.get('nome', '').strip()
        whatsapp = request.form.get('whatsapp', '').strip()
        email = request.form.get('email', '').strip()
        instagram = request.form.get('instagram', '').strip()
        from database import atualizar_cliente
        try:
            atualizar_cliente(id, nome, whatsapp, email, instagram)
            db.commit()
            flash('Cliente atualizado com sucesso.', 'success')
            return redirect(url_for('clientes'))
        except psycopg2.IntegrityError:
            db.rollback()
            flash('Erro ao atualizar cliente. Dados duplicados?', 'error')
    return render_template('cliente_form.html', cliente=cliente, today=cliente['data_cadastro'] if cliente else None, edicao=True)


@app.route('/vendas')
@login_required
def vendas():
    db = get_db()
    vendas_lista = db.execute(
        '''
        SELECT v.*, c.nome AS cliente,
            COUNT(iv.id) AS total_pecas,
            COALESCE(SUM(iv.preco_vendido), 0) + v.valor_frete AS valor_total
        FROM vendas v
        LEFT JOIN clientes c ON c.id = v.cliente_id
        LEFT JOIN itens_venda iv ON iv.venda_id = v.id
        GROUP BY v.id, c.nome
        ORDER BY v.data_venda DESC
        '''
    ).fetchall()
    return render_template('vendas.html', vendas=vendas_lista)


@app.route('/vendas/editar/<int:id>', methods=['GET', 'POST'])
@login_required
def venda_editar(id):
    from database import atualizar_venda
    db = get_db()
    venda = db.execute("SELECT * FROM vendas WHERE id = %s", (id,)).fetchone()
    clientes = db.execute("SELECT * FROM clientes ORDER BY nome").fetchall()
    if not venda:
        flash('Venda não encontrada.', 'error')
        return redirect(url_for('vendas'))
    if request.method == 'POST':
        try:
            cliente_id = int(request.form['cliente_id']) if request.form.get('cliente_id') else None
            data_venda = request.form.get('data_venda') or venda['data_venda']
            tipo_frete = request.form.get('tipo_frete')
            valor_frete = float(request.form.get('valor_frete', 0) or 0)
            status_venda = request.form.get('status_venda')
            observacoes = request.form.get('observacoes', '').strip()
            atualizar_venda(id, cliente_id, data_venda, tipo_frete, valor_frete, status_venda, observacoes)
            flash('Venda atualizada com sucesso!', 'success')
            return redirect(url_for('vendas'))
        except psycopg2.Error:
            flash('Erro ao atualizar a venda.', 'error')
    return render_template('venda_form.html', venda=venda, clientes=clientes, edicao=True)

@app.route('/vendas/nova', methods=['GET', 'POST'])
@login_required
def venda_nova():
    db = get_db()
    clientes = db.execute('SELECT * FROM clientes ORDER BY nome').fetchall()
    pecas_disponiveis = db.execute(
        "SELECT * FROM pecas WHERE status = 'disponivel' ORDER BY " + ORDEM_CODIGO
    ).fetchall()

    if request.method == 'POST':
        cliente_id = request.form.get('cliente_id')
        tipo_frete = request.form.get('tipo_frete', 'correios')
        valor_frete = float(request.form.get('valor_frete', 0) or 0)

        if tipo_frete == 'local_ssa':
            valor_frete = float(os.getenv('TAXA_LOCAL_SSA', '30'))

        pecas_selecionadas = request.form.getlist('peca_ids')
        if not cliente_id or not pecas_selecionadas:
            flash('Selecione um cliente e ao menos uma peça.', 'error')
            return redirect(url_for('venda_nova'))

        data_venda = request.form.get('data_venda') or date.today().isoformat()
        venda_id = db.execute(
            'INSERT INTO vendas (cliente_id, data_venda, tipo_frete, valor_frete, status_venda, observacoes) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id',
            (int(cliente_id), data_venda, tipo_frete, valor_frete, 'pendente', request.form.get('observacoes', '')),
        ).fetchone()['id']

        for peca_id in pecas_selecionadas:
            peca = db.execute('SELECT * FROM pecas WHERE id = %s', (int(peca_id),)).fetchone()
            if not peca:
                continue
            preco = float(request.form.get(f'preco_{peca_id}', peca['preco_venda']) or peca['preco_venda'])
            db.execute(
                'INSERT INTO itens_venda (venda_id, peca_id, preco_vendido) VALUES (%s, %s, %s)',
                (int(venda_id), int(peca_id), preco),
            )
            db.execute(
                "UPDATE pecas SET status = 'vendida', data_venda = %s WHERE id = %s",
                (data_venda, int(peca_id)),
            )
        # Totais do cliente (compras, gasto, última compra) são calculados na listagem /clientes
        db.commit()
        return redirect(url_for('vendas'))

    return render_template('venda_form.html', clientes=clientes, pecas_disponiveis=pecas_disponiveis, today=date.today().isoformat())


@app.route('/troca', methods=['GET', 'POST'])
@login_required
def troca():
    db = get_db()

    itens_vendidos = db.execute(
        '''
        SELECT iv.id, iv.venda_id, iv.peca_id, p.numero_peca, p.descricao, p.status,
               c.nome AS cliente, v.data_venda, iv.preco_vendido
        FROM itens_venda iv
        JOIN pecas p ON p.id = iv.peca_id
        JOIN vendas v ON v.id = iv.venda_id
        LEFT JOIN clientes c ON c.id = v.cliente_id
        WHERE p.status = 'vendida'
        ORDER BY v.data_venda DESC
        '''
    ).fetchall()

    if request.method == 'POST':
        item_venda_id = request.form.get('item_venda_id')
        data_devolucao = request.form.get('data_devolucao') or date.today().isoformat()
        peca_nova_id = request.form.get('peca_nova_id') or None
        diferenca_valor = float(request.form.get('diferenca_valor', 0) or 0)
        observacoes = request.form.get('observacoes', '').strip()

        item = db.execute(
            '''
            SELECT iv.*, v.data_venda, p.numero_peca, p.descricao
            FROM itens_venda iv
            JOIN vendas v ON v.id = iv.venda_id
            JOIN pecas p ON p.id = iv.peca_id
            WHERE iv.id = %s
            ''',
            (int(item_venda_id),),
        ).fetchone()

        if not item:
            flash('Item de venda não encontrado.', 'error')
            return redirect(url_for('troca'))

        dias = (para_data(data_devolucao) - para_data(item['data_venda'])).days
        if dias > 7:
            flash('Troca não permitida: o prazo máximo é de 7 dias corridos.', 'error')
            return redirect(url_for('troca'))

        db.execute(
            'INSERT INTO trocas (item_venda_id, data_devolucao, peca_nova_id, diferenca_valor, observacoes) VALUES (%s, %s, %s, %s, %s)',
            (int(item_venda_id), data_devolucao, int(peca_nova_id) if peca_nova_id else None, diferenca_valor, observacoes),
        )

        if peca_nova_id:
            db.execute("UPDATE pecas SET status = 'vendida' WHERE id = %s", (int(peca_nova_id),))

        db.commit()
        flash('Troca registrada com sucesso.', 'success')
        return redirect(url_for('troca'))

    pecas_disponiveis = db.execute("SELECT * FROM pecas WHERE status = 'disponivel' ORDER BY " + ORDEM_CODIGO).fetchall()
    return render_template('troca_form.html', itens_vendidos=itens_vendidos, pecas_disponiveis=pecas_disponiveis, today=date.today().isoformat())


@app.route('/trocas')
@login_required
def trocas_redirect():
    return redirect(url_for('troca'))


@app.route('/estoque/deletar/<int:id>', methods=['POST'])
@login_required
def deletar_peca_route(id):
    from database import deletar_peca
    try:
        deletar_peca(id)
        flash('Peça excluída com sucesso!', 'success')
    except psycopg2.Error:
        flash('Não foi possível excluir esta peça. Verifique se ela está vinculada a uma venda ou movimento.', 'error')
    return redirect(url_for('estoque'))


# ======================
# IMPORTAÇÃO DE PLANILHA (EXCEL)
# ======================
# As colunas são encontradas pelo NOME no cabeçalho (em qualquer posição/linha):
#   "Código"                                  -> numero_peca
#   "Estoque Disponível (Descrição da peça)"  -> descricao
#   "Valor de revenda"                        -> preco_venda
# As demais colunas (Valor de compra, Margem de contribuição, Índice margem %) são ignoradas.
# Categoria, marca, cor, tamanho e estado ficam vazios; status = 'disponivel'.
IMPORT_MAX_LINHAS_CABECALHO = 15  # procura o cabeçalho nas primeiras linhas


def _celula_vazia(valor):
    return valor is None or (isinstance(valor, str) and not valor.strip())


def _normalizar_cabecalho(valor):
    """'Estoque  Disponível (Descrição da peça)' -> 'estoque disponivel (descricao da peca)'"""
    import unicodedata
    texto = unicodedata.normalize('NFKD', str(valor or '')).encode('ascii', 'ignore').decode()
    return ' '.join(texto.lower().split())


# campo -> função que reconhece o cabeçalho normalizado
COLUNAS_IMPORTACAO = {
    'codigo': lambda h: h in ('codigo', 'cod', 'cod.', 'codigo da peca', 'numero', 'numero da peca'),
    'descricao': lambda h: h.startswith('estoque disponivel') or 'descricao' in h,
    'preco': lambda h: 'revenda' in h,
}
NOMES_COLUNAS = {
    'codigo': 'Código',
    'descricao': 'Estoque Disponível (Descrição da peça)',
    'preco': 'Valor de revenda',
}
DESTINO_COLUNAS = {
    'codigo': 'vira o Nº da peça',
    'descricao': 'vira a Descrição',
    'preco': 'vira o Preço',
}
# Usado no formulário de upload (estoque.html) para mostrar as colunas esperadas
app.jinja_env.globals['colunas_importacao'] = [
    (NOMES_COLUNAS[campo], DESTINO_COLUNAS[campo]) for campo in NOMES_COLUNAS
]


CODIGO_INVALIDO = object()
CODIGO_TAMANHO_MAXIMO = 50  # acima disso provavelmente é texto na coluna errada


def _normalizar_codigo(valor):
    """Código da peça como texto: aceita alfanuméricos (A001, B023) e números.
    Excel devolve códigos numéricos como float (12.0) -> '12'.
    Retorna None se vazio e CODIGO_INVALIDO se for longo demais para ser um código."""
    if _celula_vazia(valor):
        return None
    if isinstance(valor, float) and valor.is_integer():
        texto = str(int(valor))
    else:
        texto = str(valor).strip()
    return texto if len(texto) <= CODIGO_TAMANHO_MAXIMO else CODIGO_INVALIDO


def _valor_planilha(valor):
    """Números vêm prontos do Excel; textos como 'R$ 1.234,50' passam pelo parser BR."""
    if isinstance(valor, (int, float)):
        return float(valor)
    return valor_decimal(valor)


def ler_linhas_planilha(arquivo, extensao):
    """Retorna todas as linhas da 1ª aba como lista de (numero_linha, [valores])."""
    if extensao == '.xlsx':
        from openpyxl import load_workbook
        wb = load_workbook(arquivo, read_only=True, data_only=True)  # data_only: valor calculado das fórmulas
        try:
            return [(n, list(linha)) for n, linha in enumerate(wb.worksheets[0].iter_rows(values_only=True), start=1)]
        finally:
            wb.close()

    import xlrd  # .xls (formato antigo)
    ws = xlrd.open_workbook(file_contents=arquivo.read()).sheet_by_index(0)
    return [(idx + 1, [None if v == '' else v for v in ws.row_values(idx)]) for idx in range(ws.nrows)]


def mapear_colunas(linhas):
    """Encontra a linha de cabeçalho e o índice de cada coluna usada.
    Retorna (numero_linha_cabecalho, {campo: indice}); levanta ValueError com mensagem amigável."""
    melhor = (None, {})
    for numero_linha, valores in linhas[:IMPORT_MAX_LINHAS_CABECALHO]:
        encontrados = {}
        for indice, valor in enumerate(valores):
            cabecalho = _normalizar_cabecalho(valor)
            if not cabecalho:
                continue
            for campo, reconhece in COLUNAS_IMPORTACAO.items():
                if campo not in encontrados and reconhece(cabecalho):
                    encontrados[campo] = indice
                    break
        if len(encontrados) > len(melhor[1]):
            melhor = (numero_linha, encontrados)
        if len(encontrados) == len(COLUNAS_IMPORTACAO):
            return numero_linha, encontrados
    faltando = [NOMES_COLUNAS[c] for c in COLUNAS_IMPORTACAO if c not in melhor[1]]
    raise ValueError('Coluna(s) não encontrada(s) no cabeçalho da planilha: ' + ', '.join(f'"{f}"' for f in faltando) + '.')


@app.route('/admin/import-excel', methods=['POST'])
@login_required
def importar_excel():
    arquivo = request.files.get('planilha')
    if not arquivo or not arquivo.filename:
        flash('Selecione uma planilha (.xlsx ou .xls) para importar.', 'error')
        return redirect(url_for('estoque'))

    extensao = os.path.splitext(arquivo.filename)[1].lower()
    if extensao not in {'.xlsx', '.xls'}:
        flash('Formato inválido. Envie um arquivo .xlsx ou .xls.', 'error')
        return redirect(url_for('estoque'))

    try:
        linhas = ler_linhas_planilha(arquivo.stream, extensao)
    except Exception:
        app.logger.exception('Falha ao ler planilha importada')
        flash('Não foi possível ler a planilha. Confira se o arquivo não está corrompido ou protegido por senha.', 'error')
        return redirect(url_for('estoque'))

    try:
        linha_cabecalho, colunas = mapear_colunas(linhas)
    except ValueError as e:
        flash(str(e), 'error')
        return redirect(url_for('estoque'))

    def celula(valores, campo):
        indice = colunas[campo]
        return valores[indice] if indice < len(valores) else None

    db = get_db()
    inseridas = atualizadas = 0
    sem_codigo = []
    codigo_invalido = []
    hoje = date.today().isoformat()

    try:
        for numero_linha, valores in linhas:
            if numero_linha <= linha_cabecalho:
                continue
            codigo, descricao, revenda = (celula(valores, c) for c in ('codigo', 'descricao', 'preco'))
            if all(_celula_vazia(v) for v in (codigo, descricao, revenda)):
                continue  # linha totalmente vazia

            codigo = _normalizar_codigo(codigo)
            if codigo is None:
                # Sem código não há como fazer upsert com segurança (ex.: linha de total no rodapé)
                sem_codigo.append(numero_linha)
                continue
            if codigo is CODIGO_INVALIDO:
                codigo_invalido.append(numero_linha)
                continue

            descricao = None if _celula_vazia(descricao) else str(descricao).strip()
            preco_venda = _valor_planilha(revenda)

            # Códigos não diferenciam maiúsculas/minúsculas: 'a001' atualiza a peça 'A001'
            existente = db.execute('SELECT id FROM pecas WHERE lower(numero_peca) = lower(%s)', (codigo,)).fetchone()
            if existente:
                # Só descrição e preço; status, categoria etc. não são tocados
                # (uma peça vendida/reservada não volta ao estoque por reimportação).
                db.execute(
                    'UPDATE pecas SET descricao = COALESCE(%s, descricao), preco_venda = %s WHERE id = %s',
                    (descricao, preco_venda, existente['id']),
                )
                atualizadas += 1
            else:
                db.execute(
                    '''
                    INSERT INTO pecas (
                        numero_peca, categoria_id, descricao, marca, cor, tamanho,
                        estado_conservacao, preco_custo, preco_venda, status,
                        observacoes, data_entrada
                    ) VALUES (%s, NULL, %s, '', '', '', '', NULL, %s, 'disponivel', %s, %s)
                    ''',
                    (codigo, descricao, preco_venda, 'Importado da planilha', hoje),
                )
                inseridas += 1
        db.commit()
    except psycopg2.Error:
        db.rollback()
        app.logger.exception('Falha ao gravar importação')
        flash('Erro ao gravar os dados da planilha. Nenhuma alteração foi salva.', 'error')
        return redirect(url_for('estoque'))

    mensagem = f'Importação concluída: {inseridas} peça(s) nova(s), {atualizadas} atualizada(s).'
    def _amostra(linhas_puladas):
        return ', '.join(map(str, linhas_puladas[:10])) + ('…' if len(linhas_puladas) > 10 else '')
    if sem_codigo:
        mensagem += f' {len(sem_codigo)} linha(s) sem código ignorada(s) (linhas {_amostra(sem_codigo)}).'
    if codigo_invalido:
        mensagem += (f' {len(codigo_invalido)} linha(s) ignorada(s) com código de mais de '
                     f'{CODIGO_TAMANHO_MAXIMO} caracteres (linhas {_amostra(codigo_invalido)}).')
    flash(mensagem, 'success')
    return redirect(url_for('estoque'))


@app.route('/relatorios')
@login_required
def relatorios():
    db = get_db()
    total_vendas = db.execute('SELECT COUNT(*) AS total FROM vendas').fetchone()['total']
    faturamento = db.execute('''
        SELECT 
          COALESCE(SUM(iv.preco_vendido), 0) + COALESCE(SUM(v.valor_frete), 0) AS total
        FROM vendas v
        JOIN itens_venda iv ON v.id = iv.venda_id
        WHERE v.status_venda != 'cancelada'
    ''').fetchone()['total']
    peca_mais_vendida = db.execute(
        '''
        SELECT p.numero_peca, p.descricao, COUNT(iv.id) AS quantidade
        FROM itens_venda iv
        JOIN pecas p ON p.id = iv.peca_id
        GROUP BY p.id, p.numero_peca, p.descricao
        ORDER BY quantidade DESC, p.numero_peca ASC
        LIMIT 1
        '''
    ).fetchone()
    categorias = db.execute(
        '''
        SELECT c.nome, COUNT(p.id) AS total
        FROM categorias c
        LEFT JOIN pecas p ON p.categoria_id = c.id
        GROUP BY c.id, c.nome
        ORDER BY total DESC
        '''
    ).fetchall()

    return render_template(
        'relatorios.html',
        total_vendas=total_vendas,
        faturamento=faturamento,
        peca_mais_vendida=peca_mais_vendida,
        categorias=categorias,
    )



@app.route('/health')
def health():
    return {'status': 'ok'}


# Error Handlers globais Flask (conforme diretriz)
@app.errorhandler(psycopg2.IntegrityError)
def handle_integrity_error(e):
    flash('Operação inválida. Dados duplicados, inexistentes ou violação de restrição.', 'error')
    return render_template('erro.html', erro=e), 400

@app.errorhandler(ValueError)
def handle_value_error(e):
    flash('Valor informado inconsistente/fora do permitido.', 'error')
    return render_template('erro.html', erro=e), 400

@app.errorhandler(Exception)
def handle_exception(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return e  # 404/405 etc. seguem como erro HTTP normal, não como erro interno 500
    import traceback
    print('Erro interno:', traceback.format_exc())
    flash('Erro interno inesperado. Tente novamente e, se persistir, contate o suporte.', 'error')
    return render_template('erro.html', erro='Erro interno.'), 500
@app.route('/favicon.ico')
def favicon():
    return send_from_directory(
        os.path.join(app.root_path, 'static'),
        'logo.png',
        mimetype='image/png'
    )

# ======================
# ÁREA PÚBLICA/COMUNIDADE FRESHSALCITY
# ======================

@app.route("/vitrine")
def vitrine():
    db = get_db()
    categorias = db.execute('SELECT * FROM categorias ORDER BY nome').fetchall()
    filtro_categoria = request.args.get('categoria', '')
    termo = request.args.get('q', '').strip()
    query = "SELECT p.*, c.nome as categoria_nome FROM pecas p LEFT JOIN categorias c ON p.categoria_id = c.id WHERE p.status='disponivel'"
    params = []
    if filtro_categoria:
        query += " AND p.categoria_id = %s"
        params.append(filtro_categoria)
    if termo:
        query += " AND (p.descricao ILIKE %s OR p.marca ILIKE %s)"
        params.extend([f"%{termo}%", f"%{termo}%"])
    query += " ORDER BY p.data_entrada DESC"
    pecas = db.execute(query, params).fetchall()
    return render_template("vitrine.html", pecas=pecas, categorias=categorias, filtro_categoria=filtro_categoria, busca=termo)

@app.route("/vitrine/produto/<int:peca_id>", methods=["GET", "POST"])
def produto_detalhe(peca_id):
    db = get_db()
    peca = db.execute("SELECT p.*, c.nome as categoria FROM pecas p LEFT JOIN categorias c ON p.categoria_id = c.id WHERE p.id=%s", (peca_id,)).fetchone()
    comentarios = db.execute("SELECT * FROM comentarios_pecas WHERE peca_id=%s ORDER BY data_criacao DESC", (peca_id,)).fetchall()
    if request.method == "POST":
        autor_nome = request.form.get("autor_nome", "").strip()
        autor_contato = request.form.get("autor_contato", "").strip()
        mensagem = request.form.get("mensagem", "").strip()
        if autor_nome and mensagem:
            db.execute("INSERT INTO comentarios_pecas (peca_id, autor_nome, autor_contato, mensagem) VALUES (%s, %s, %s, %s)",
                       (peca_id, autor_nome, autor_contato, mensagem))
            db.commit()
            flash("Comentário enviado!", "success")
        return redirect(request.url)
    return render_template("produto_detalhe.html", peca=peca, comentarios=comentarios)

@app.route("/vitrine/reservar/<int:peca_id>", methods=["POST"])
def reservar_peca(peca_id):
    db = get_db()
    nome = request.form.get("cliente_nome", "").strip()
    whatsapp = request.form.get("cliente_whatsapp", "").strip()
    if not nome or not whatsapp:
        flash("Preencha nome e WhatsApp para reservar.", "error")
        return redirect(url_for("produto_detalhe", peca_id=peca_id))
    db.execute("INSERT INTO reservas_pecas (peca_id, cliente_nome, cliente_whatsapp) VALUES (%s, %s, %s)",
               (peca_id, nome, whatsapp))
    db.execute("UPDATE pecas SET status='reservado' WHERE id=%s", (peca_id,))
    db.commit()
    flash("Reserva registrada! Aguarde nosso contato.", "success")
    return redirect(url_for("produto_detalhe", peca_id=peca_id))

# ======================
# MODERAÇÃO (ADMIN) - PROTEGIDO
# ======================
UPLOAD_FOLDER = os.path.join(app.root_path, 'static', 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

@app.route("/admin/comentarios/responder/<int:id>", methods=["POST"])
@login_required
def admin_responder_comentario(id):
    resposta = request.form.get("resposta_admin", "").strip()
    db = get_db()
    db.execute("UPDATE comentarios_pecas SET resposta_admin = %s WHERE id = %s", (resposta, id))
    db.commit()
    flash("Resposta enviada!", "success")
    return redirect(request.referrer or url_for("dashboard"))

@app.context_processor
def inject_current_year():
    from datetime import datetime
    return {'current_year': datetime.now().year}
import os
@app.context_processor
def utility_processor():
    def resolve_foto(foto):
        if not foto or str(foto).strip().lower() in ['none', '', 'null']:
            return url_for('static', filename='logo.png')
        foto_str = str(foto).replace('\\', '/').strip()
        # Se for url externa, retorna direto
        if foto_str.startswith('http://') or foto_str.startswith('https://'):
            return foto_str
        # Extrai apenas o nome do arquivo
        nome_arquivo = os.path.basename(foto_str)
        # Testa static/uploads/
        path_uploads = os.path.join(app.static_folder, 'uploads', nome_arquivo)
        if os.path.exists(path_uploads):
            return url_for('static', filename=f'uploads/{nome_arquivo}')
        # Testa static/fotos/
        path_fotos = os.path.join(app.static_folder, 'fotos', nome_arquivo)
        if os.path.exists(path_fotos):
            return url_for('static', filename=f'fotos/{nome_arquivo}')
        # Testa static/
        path_root = os.path.join(app.static_folder, nome_arquivo)
        if os.path.exists(path_root):
            return url_for('static', filename=nome_arquivo)
        # Fallback logo
        return url_for('static', filename='logo.png')
    return dict(resolve_foto=resolve_foto)






if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5000)))

