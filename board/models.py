import sqlite3
import json
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent / "board.db"

def init_db():
    """Inicializa o banco de dados."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL,
            cliente_nome TEXT,
            status TEXT DEFAULT 'pronto',
            imagem_referencia_url TEXT,
            prompt TEXT,
            feedback_cliente TEXT,
            imagem_final_url TEXT,
            historico_prompts TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    # Migração: adiciona num_ajustes se não existir
    try:
        c.execute("ALTER TABLE cards ADD COLUMN num_ajustes INTEGER DEFAULT 0")
        conn.commit()
    except Exception:
        pass
    conn.close()

class Card:
    """Model para cards do board."""

    @staticmethod
    def create(phone: str, cliente_nome: str, imagem_ref: str, prompt: str,
               valor: int = 50) -> dict:
        """Cria um novo card. valor=0 para pedido grátis, 50 para pago."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''
            INSERT INTO cards (phone, cliente_nome, status, imagem_referencia_url, prompt,
                               historico_prompts, valor, cobrado)
            VALUES (?, ?, 'pronto', ?, ?, ?, ?, 0)
        ''', (phone, cliente_nome, imagem_ref, prompt, json.dumps([prompt]), valor))
        conn.commit()
        card_id = c.lastrowid
        conn.close()
        return {"id": card_id, "status": "pronto", "valor": valor}

    @staticmethod
    def get_by_id(card_id: int) -> dict:
        """Busca um card por ID."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('SELECT * FROM cards WHERE id = ?', (card_id,))
        row = c.fetchone()
        conn.close()

        if not row:
            return None

        return dict(row)

    @staticmethod
    def get_by_phone(phone: str) -> dict:
        """Busca o card mais recente por telefone (qualquer status)."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('''
            SELECT * FROM cards WHERE phone = ? ORDER BY created_at DESC LIMIT 1
        ''', (phone,))
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def get_active_by_phone(phone: str) -> dict:
        """Busca o card ativo mais recente (ignora fechados).
        Retorna None se todos os cards do cliente já estiverem fechados."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('''
            SELECT * FROM cards
            WHERE phone = ? AND status != 'fechado'
            ORDER BY created_at DESC LIMIT 1
        ''', (phone,))
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def list_by_status(status: str) -> list:
        """Lista cards por status."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('''
            SELECT * FROM cards WHERE status = ? ORDER BY created_at DESC
        ''', (status,))
        rows = c.fetchall()
        conn.close()

        return [dict(row) for row in rows]

    @staticmethod
    def update_status(card_id: int, status: str) -> bool:
        """Atualiza o status de um card. Dispara ABTest.record_outcome ao fechar."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        # Busca phone antes de atualizar (para o A/B record)
        c.execute("SELECT phone FROM cards WHERE id=?", (card_id,))
        phone_row = c.fetchone()
        c.execute('''
            UPDATE cards SET status = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (status, card_id))
        conn.commit()
        success = c.rowcount > 0
        conn.close()
        # Registra vitória no A/B quando o card é fechado via dashboard
        if success and status == "fechado" and phone_row:
            try:
                ABTest.record_outcome(phone_row[0], "won")
            except Exception:
                pass
        return success

    @staticmethod
    def set_reference_and_prompt(card_id: int, imagem_url: str, prompt: str) -> bool:
        """Salva imagem de referência e prompt gerado por visão."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''
            UPDATE cards
            SET imagem_referencia_url = ?, prompt = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (imagem_url, prompt, card_id))
        conn.commit()
        success = c.rowcount > 0
        conn.close()
        return success

    @staticmethod
    def update_prompt(card_id: int, prompt: str) -> bool:
        """Atualiza o prompt/briefing acumulado do card em tempo real."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''
            UPDATE cards SET prompt = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?
        ''', (prompt, card_id))
        conn.commit()
        success = c.rowcount > 0
        conn.close()
        return success

    @staticmethod
    def set_aguardando_pagamento(card_id: int, clean_url: str) -> bool:
        """Marca card como aguardando_pagamento; salva URL da imagem limpa (sem marca d'água)."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''
            UPDATE cards
            SET status='aguardando_pagamento', imagem_final_url=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
        ''', (clean_url, card_id))
        conn.commit()
        success = c.rowcount > 0
        conn.close()
        return success

    @staticmethod
    def upload_imagem(card_id: int, imagem_url: str) -> bool:
        """Salva a imagem final gerada."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''
            UPDATE cards
            SET imagem_final_url = ?, status = 'entregue', updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (imagem_url, card_id))
        conn.commit()
        success = c.rowcount > 0
        conn.close()
        return success

    @staticmethod
    def request_adjustment(card_id: int, feedback: str, novo_prompt: str) -> bool:
        """Cliente pede ajuste — salva feedback e novo prompt."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Busca prompts anteriores
        c.execute('SELECT historico_prompts FROM cards WHERE id = ?', (card_id,))
        row = c.fetchone()
        historico = json.loads(row[0]) if row and row[0] else []
        historico.append(novo_prompt)

        c.execute('''
            UPDATE cards
            SET feedback_cliente = ?, prompt = ?, historico_prompts = ?, status = 'ajuste',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (feedback, novo_prompt, json.dumps(historico), card_id))
        conn.commit()
        success = c.rowcount > 0
        conn.close()
        return success

    @staticmethod
    def count_closed(phone: str) -> int:
        """Retorna quantos cards fechados o cliente já teve (inclui grátis)."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM cards WHERE phone=? AND status='fechado'", (phone,))
        n = c.fetchone()[0]
        conn.close()
        return n

    @staticmethod
    def increment_ajustes(card_id: int) -> int:
        """Incrementa o contador de ajustes do card. Retorna o novo total."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE cards SET num_ajustes = COALESCE(num_ajustes,0)+1, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (card_id,)
        )
        conn.commit()
        c.execute("SELECT num_ajustes FROM cards WHERE id=?", (card_id,))
        row = c.fetchone()
        conn.close()
        return row[0] if row else 1

    @staticmethod
    def get_num_ajustes(card_id: int) -> int:
        """Retorna quantos ajustes este card já teve."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT COALESCE(num_ajustes,0) FROM cards WHERE id=?", (card_id,))
        row = c.fetchone()
        conn.close()
        return row[0] if row else 0

    @staticmethod
    def get_pending_billing(phone: str) -> dict:
        """Retorna total a cobrar: cards fechados, pagos (valor>0) e ainda não cobrados."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute(
            "SELECT id, prompt, valor FROM cards "
            "WHERE phone=? AND status='fechado' AND cobrado=0 AND valor>0",
            (phone,)
        )
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        total = sum(r["valor"] for r in rows)
        return {"cards": rows, "count": len(rows), "total": total}

    @staticmethod
    def close_all_active(phone: str) -> int:
        """Fecha todos os cards ativos (entregue/ajuste/pronto) do cliente. Retorna quantidade."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        # 'aguardando_pagamento' NÃO é fechado aqui — só após confirmação manual do operador
        c.execute(
            "UPDATE cards SET status='fechado', updated_at=CURRENT_TIMESTAMP "
            "WHERE phone=? AND status IN ('entregue','ajuste','pronto')",
            (phone,)
        )
        n = c.rowcount
        conn.commit()
        conn.close()
        return n

    @staticmethod
    def mark_billed(phone: str) -> int:
        """Marca como cobrados todos os cards fechados não pagos. Retorna quantidade."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE cards SET cobrado=1 WHERE phone=? AND status='fechado' AND cobrado=0 AND valor>0",
            (phone,)
        )
        n = c.rowcount
        conn.commit()
        conn.close()
        return n

    @staticmethod
    def set_all_aguardando_pagamento(phone: str) -> int:
        """Move todos os cards 'entregue' do cliente para 'aguardando_pagamento'.
        Chamado quando o cliente aprova todas as imagens e há cobrança."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE cards SET status='aguardando_pagamento', updated_at=CURRENT_TIMESTAMP "
            "WHERE phone=? AND status='entregue'",
            (phone,)
        )
        n = c.rowcount
        conn.commit()
        conn.close()
        return n

    @staticmethod
    def count_pending_uploads(phone: str) -> int:
        """Conta cards ainda em 'pronto' ou 'ajuste' (aguardando upload do operador).
        Usado para verificar se todos os cards da sessão já foram entregues."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT COUNT(*) FROM cards WHERE phone=? AND status IN ('pronto','ajuste')",
            (phone,)
        )
        n = c.fetchone()[0]
        conn.close()
        return n

    @staticmethod
    def get_valor_total_entregue(phone: str) -> int:
        """Retorna soma dos valores de todos os cards 'entregue' do cliente."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT COALESCE(SUM(valor),0) FROM cards WHERE phone=? AND status='entregue'",
            (phone,)
        )
        total = c.fetchone()[0]
        conn.close()
        return total or 0

    @staticmethod
    def get_all() -> list:
        """Retorna todos os cards para o board."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('SELECT * FROM cards ORDER BY updated_at DESC')
        rows = c.fetchall()
        conn.close()

        return [dict(row) for row in rows]


# ── Modelo para Histórico de Conversas ────────────────────────────────────────
def init_conversations_db():
    """Inicializa tabela de histórico de conversas."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL,
            message TEXT NOT NULL,
            role TEXT DEFAULT 'cliente',  -- cliente, agente, agente_error, system
            state TEXT DEFAULT 'INICIANDO',
            metadata TEXT,  -- JSON com informações extras
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('''CREATE INDEX IF NOT EXISTS idx_phone_time ON conversations(phone, created_at)''')
    conn.commit()
    conn.close()


class Conversation:
    """Model para histórico de conversas."""

    @staticmethod
    def save_message(phone: str, message: str, role: str = "cliente",
                    state: str = "INICIANDO", metadata: dict = None) -> int:
        """Salva uma mensagem no histórico."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        meta_json = json.dumps(metadata) if metadata else None

        c.execute('''
            INSERT INTO conversations (phone, message, role, state, metadata)
            VALUES (?, ?, ?, ?, ?)
        ''', (phone, message, role, state, meta_json))

        conn.commit()
        msg_id = c.lastrowid
        conn.close()

        return msg_id

    @staticmethod
    def update_last_agent_message(phone: str, new_text: str) -> bool:
        """Atualiza o texto da última mensagem do agente para este telefone.
        Usado pelo agente revisor quando corrige a resposta antes do envio."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT id FROM conversations WHERE phone=? AND role='agente' "
            "ORDER BY id DESC LIMIT 1", (phone,)
        )
        row = c.fetchone()
        if row:
            c.execute("UPDATE conversations SET message=? WHERE id=?", (new_text, row[0]))
            conn.commit()
        ok = bool(row)
        conn.close()
        return ok

    @staticmethod
    def get_history(phone: str, limit: int = 50) -> list:
        """Busca histórico de conversa."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        c.execute('''
            SELECT * FROM conversations
            WHERE phone = ?
            ORDER BY created_at DESC
            LIMIT ?
        ''', (phone, limit))

        rows = c.fetchall()
        conn.close()

        return [dict(row) for row in reversed(rows)]  # Reverter para ordem cronológica

    @staticmethod
    def get_last_message(phone: str, role: str = None) -> dict:
        """Busca última mensagem do cliente ou agente."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        if role:
            c.execute('''
                SELECT * FROM conversations
                WHERE phone = ? AND role = ?
                ORDER BY created_at DESC
                LIMIT 1
            ''', (phone, role))
        else:
            c.execute('''
                SELECT * FROM conversations
                WHERE phone = ?
                ORDER BY created_at DESC
                LIMIT 1
            ''', (phone,))

        row = c.fetchone()
        conn.close()

        return dict(row) if row else None

    @staticmethod
    def get_last_timestamp(phone: str) -> float:
        """Retorna o Unix timestamp da última mensagem registrada para o telefone.
        Retorna 0.0 se não houver histórico."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT created_at FROM conversations WHERE phone = ? ORDER BY created_at DESC LIMIT 1",
            (phone,)
        )
        row = c.fetchone()
        conn.close()
        if not row:
            return 0.0
        try:
            from datetime import timezone
            dt = datetime.fromisoformat(str(row[0]))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            return 0.0

    @staticmethod
    def get_formatted_history(phone: str, limit: int = 20) -> str:
        """Retorna histórico formatado para passar aos agentes."""
        history = Conversation.get_history(phone, limit)

        formatted = []
        for msg in history:
            role = msg.get('role', 'cliente')
            text = msg.get('message', '')
            timestamp = msg.get('created_at', '')

            if role == 'cliente':
                formatted.append(f"CLIENTE: {text}")
            elif role == 'agente':
                formatted.append(f"AGENTE: {text}")
            else:
                formatted.append(f"SISTEMA: {text}")

        return "\n".join(formatted) if formatted else "[Sem histórico anterior]"

    @staticmethod
    def get_current_state(phone: str) -> str:
        """Retorna o estado atual da conversa (último state salvo)."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT state FROM conversations WHERE phone = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (phone,)
        )
        row = c.fetchone()
        conn.close()
        return row[0] if row else "INICIANDO"

    @staticmethod
    def get_conversando() -> list:
        """
        Retorna lista de clientes em conversa ativa (INICIANDO ou BRIEFING)
        que ainda não têm card criado (não aparecem no kanban como pronto/ajuste/etc).
        Cada item: {phone, nome, last_message, last_role, updated_at, state}
        """
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        # Pega o último state e última mensagem por phone
        c.execute('''
            SELECT
                c.phone,
                c.state,
                c.message   AS last_message,
                c.role      AS last_role,
                c.created_at AS updated_at,
                COALESCE(p.nome, '') AS nome
            FROM conversations c
            LEFT JOIN client_profiles p ON p.phone = c.phone
            WHERE c.id IN (
                SELECT MAX(id) FROM conversations GROUP BY phone
            )
            AND c.state IN ('INICIANDO', 'BRIEFING', 'ORCAMENTO')
            ORDER BY c.created_at DESC
        ''')
        rows = c.fetchall()
        conn.close()

        # Filtra phones que já têm card ativo no kanban (pronto/ajuste/entregue/aguardando)
        active_statuses = {'pronto', 'ajuste', 'entregue', 'aguardando_pagamento'}
        c2 = sqlite3.connect(DB_PATH).cursor()
        c2.execute("SELECT DISTINCT phone FROM cards WHERE status IN ('pronto','ajuste','entregue','aguardando_pagamento')")
        phones_with_card = {r[0] for r in c2.fetchall()}

        result = []
        for row in rows:
            d = dict(row)
            if d["phone"] not in phones_with_card:
                result.append(d)
        return result

    @staticmethod
    def get_recent(limit: int = 30) -> list:
        """Mensagens mais recentes de TODOS os clientes (feed do dashboard)."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('''
            SELECT * FROM conversations
            ORDER BY created_at DESC, id DESC
            LIMIT ?
        ''', (limit,))
        rows = c.fetchall()
        conn.close()
        return [dict(row) for row in reversed(rows)]  # ordem cronológica

    @staticmethod
    def count() -> int:
        """Total de mensagens trocadas."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('SELECT COUNT(*) FROM conversations')
        n = c.fetchone()[0]
        conn.close()
        return n

    @staticmethod
    def count_clientes() -> int:
        """Total de clientes únicos (por telefone)."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('SELECT COUNT(DISTINCT phone) FROM conversations')
        n = c.fetchone()[0]
        conn.close()
        return n


# ── Modelo de Perfil de Cliente ──────────────────────────────────────────────
def init_client_profiles_db():
    """Inicializa tabela de perfis/estilo de clientes."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS client_profiles (
            phone TEXT PRIMARY KEY,
            nome TEXT DEFAULT '',
            style_notes TEXT,
            total_pedidos INTEGER DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    # Migrações: adiciona colunas caso o banco já exista sem elas
    for migration in [
        "ALTER TABLE client_profiles ADD COLUMN nome TEXT DEFAULT ''",
        "ALTER TABLE client_profiles ADD COLUMN ads_pending_qty INTEGER DEFAULT 0",
        "ALTER TABLE client_profiles ADD COLUMN ads_pending_tipo TEXT DEFAULT ''",
        "ALTER TABLE client_profiles ADD COLUMN pending_image_ref TEXT DEFAULT ''",
    ]:
        try:
            c.execute(migration)
        except Exception:
            pass  # coluna já existe
    conn.commit()
    conn.close()


class ClientProfile:
    """Memória de estilo e preferências do cliente para reutilizar em pedidos futuros."""

    @staticmethod
    def save(phone: str, style_notes: str) -> None:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''
            INSERT INTO client_profiles (phone, style_notes, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(phone) DO UPDATE SET
                style_notes = excluded.style_notes,
                updated_at  = CURRENT_TIMESTAMP
        ''', (phone, style_notes[:500]))
        conn.commit()
        conn.close()

    @staticmethod
    def get(phone: str) -> str:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('SELECT style_notes FROM client_profiles WHERE phone = ?', (phone,))
        row = c.fetchone()
        conn.close()
        return row[0] if row else ""

    @staticmethod
    def save_nome(phone: str, nome: str) -> None:
        """Salva o primeiro nome do cliente."""
        conn = sqlite3.connect(DB_PATH)
        conn.execute('''
            INSERT INTO client_profiles (phone, nome, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(phone) DO UPDATE SET
                nome = excluded.nome,
                updated_at = CURRENT_TIMESTAMP
        ''', (phone, nome.strip()[:50]))
        conn.commit()
        conn.close()

    @staticmethod
    def get_nome(phone: str) -> str:
        """Retorna o primeiro nome do cliente, ou '' se não coletado ainda."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('SELECT nome FROM client_profiles WHERE phone = ?', (phone,))
        row = c.fetchone()
        conn.close()
        return (row[0] or "").strip() if row else ""

    # ── Fotos pendentes de lead de Ads (teste grátis + restantes pagas) ───────

    @staticmethod
    def save_ads_pending(phone: str, qty: int, tipo: str) -> None:
        """Registra quantas fotos do lead de Ads ficaram pendentes após o teste grátis."""
        conn = sqlite3.connect(DB_PATH)
        conn.execute('''
            INSERT INTO client_profiles (phone, ads_pending_qty, ads_pending_tipo, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(phone) DO UPDATE SET
                ads_pending_qty  = excluded.ads_pending_qty,
                ads_pending_tipo = excluded.ads_pending_tipo,
                updated_at       = CURRENT_TIMESTAMP
        ''', (phone, max(0, qty), tipo.strip()[:100]))
        conn.commit()
        conn.close()

    @staticmethod
    def get_ads_pending(phone: str) -> dict | None:
        """Retorna {qty, tipo} se houver fotos pendentes do Ads, ou None."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            'SELECT ads_pending_qty, ads_pending_tipo FROM client_profiles WHERE phone = ?',
            (phone,)
        )
        row = c.fetchone()
        conn.close()
        if row and row[0] and row[0] > 0:
            return {"qty": row[0], "tipo": row[1] or "foto de produto"}
        return None

    @staticmethod
    def clear_ads_pending(phone: str) -> None:
        """Limpa as fotos pendentes após o cliente confirmar ou desistir."""
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "UPDATE client_profiles SET ads_pending_qty=0, ads_pending_tipo='' WHERE phone=?",
            (phone,)
        )
        conn.commit()
        conn.close()

    @staticmethod
    def set_pending_image(phone: str, image_url: str) -> None:
        """Guarda URL de imagem de referência enviada antes de confirmar pedido.
        Usado pra criar o card depois, quando o cliente realmente confirmar."""
        conn = sqlite3.connect(DB_PATH)
        conn.execute('''
            INSERT INTO client_profiles (phone, pending_image_ref, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(phone) DO UPDATE SET
                pending_image_ref = excluded.pending_image_ref,
                updated_at        = CURRENT_TIMESTAMP
        ''', (phone, image_url or ""))
        conn.commit()
        conn.close()

    @staticmethod
    def get_pending_image(phone: str) -> str:
        """Retorna URL pendente, ou '' se nada."""
        conn = sqlite3.connect(DB_PATH)
        try:
            row = conn.execute(
                "SELECT pending_image_ref FROM client_profiles WHERE phone=?", (phone,)
            ).fetchone()
        except Exception:
            row = None
        conn.close()
        return (row[0] if row else "") or ""

    @staticmethod
    def clear_pending_image(phone: str) -> None:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute(
                "UPDATE client_profiles SET pending_image_ref='' WHERE phone=?", (phone,)
            )
            conn.commit()
        except Exception:
            pass
        conn.close()

    @staticmethod
    def get_financial_stats() -> dict:
        """Métricas financeiras globais para o dashboard."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        # Faturamento total (cobrado)
        c.execute("SELECT COALESCE(SUM(valor),0) FROM cards WHERE status='fechado' AND cobrado=1")
        faturamento = c.fetchone()[0]
        # Ticket médio (pedidos pagos fechados)
        c.execute("SELECT COALESCE(AVG(valor),0), COUNT(*) FROM cards WHERE status='fechado' AND valor>0")
        row = c.fetchone()
        ticket_medio, pedidos_pagos = row[0], row[1]
        # Taxa de conversão: fechados / (total não-iniciando)
        c.execute("SELECT COUNT(*) FROM cards WHERE status != 'fechado'")
        em_aberto = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM cards WHERE status = 'fechado'")
        fechados = c.fetchone()[0]
        total = em_aberto + fechados
        taxa = round(fechados / total * 100, 1) if total > 0 else 0
        # Faturamento do dia
        c.execute(
            "SELECT COALESCE(SUM(valor),0) FROM cards "
            "WHERE status='fechado' AND cobrado=1 AND DATE(updated_at)=DATE('now')"
        )
        faturamento_hoje = c.fetchone()[0]
        conn.close()
        return {
            "faturamento_total": faturamento,
            "faturamento_hoje":  faturamento_hoje,
            "ticket_medio":      round(ticket_medio, 2),
            "pedidos_pagos":     pedidos_pagos,
            "taxa_conversao":    taxa,
        }


# ── Controle do Bot (pausa / retomada) ───────────────────────────────────────
def init_bot_control_db():
    """Tabela para pausar o bot por número, permitindo atendimento humano."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS bot_control (
            phone TEXT PRIMARY KEY,
            paused INTEGER DEFAULT 0,
            paused_at TIMESTAMP,
            note TEXT
        )
    ''')
    conn.commit()
    conn.close()


class BotControl:
    """Pausa/retoma o bot para um número específico."""

    @staticmethod
    def is_paused(phone: str) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT paused FROM bot_control WHERE phone=?", (phone,))
        row = c.fetchone()
        conn.close()
        return bool(row and row[0])

    @staticmethod
    def pause(phone: str, note: str = "") -> None:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('''
            INSERT INTO bot_control (phone, paused, paused_at, note)
            VALUES (?, 1, CURRENT_TIMESTAMP, ?)
            ON CONFLICT(phone) DO UPDATE SET
                paused=1, paused_at=CURRENT_TIMESTAMP, note=excluded.note
        ''', (phone, note))
        conn.commit()
        conn.close()

    @staticmethod
    def resume(phone: str) -> None:
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "UPDATE bot_control SET paused=0 WHERE phone=?", (phone,)
        )
        conn.commit()
        conn.close()

    @staticmethod
    def get_paused() -> list:
        """Retorna lista de phones com bot pausado."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT phone, paused_at, note FROM bot_control WHERE paused=1")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows


# ── Modelo de Prospecção Ativa ───────────────────────────────────────────────
def init_prospects_db():
    """Inicializa tabela de prospectos para disparos ativos."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS prospects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL UNIQUE,
            nome TEXT,
            negocio TEXT,
            notas TEXT,
            lote TEXT DEFAULT '',
            abordagem TEXT DEFAULT 'padrao',
            img_antes TEXT DEFAULT '',
            img_depois TEXT DEFAULT '',
            status TEXT DEFAULT 'pendente',
            tentativas INTEGER DEFAULT 0,
            ultimo_envio TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    # Migrações: adiciona colunas se não existirem
    for col, definition in [
        ("lote",      "TEXT DEFAULT ''"),
        ("abordagem", "TEXT DEFAULT 'padrao'"),
        ("img_antes", "TEXT DEFAULT ''"),
        ("img_depois","TEXT DEFAULT ''"),
    ]:
        try:
            c.execute(f"ALTER TABLE prospects ADD COLUMN {col} {definition}")
            conn.commit()
        except Exception:
            pass
    conn.commit()
    conn.close()


class Prospect:
    """Prospectos para disparo ativo (outbound)."""

    @staticmethod
    def create(phone: str, nome: str, negocio: str, notas: str = "", lote: str = "") -> dict:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        try:
            c.execute('''
                INSERT INTO prospects (phone, nome, negocio, notas, lote)
                VALUES (?, ?, ?, ?, ?)
            ''', (phone.strip(), nome.strip(), negocio.strip(), notas.strip(), (lote or "").strip()))
            conn.commit()
            pid = c.lastrowid
        except Exception:
            conn.close()
            raise
        conn.close()
        return {"id": pid, "phone": phone, "nome": nome, "negocio": negocio, "lote": lote, "status": "pendente"}

    @staticmethod
    def get_all(lote: str = None) -> list:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        if lote is not None:
            c.execute("SELECT * FROM prospects WHERE lote=? ORDER BY created_at DESC", (lote,))
        else:
            c.execute("SELECT * FROM prospects ORDER BY created_at DESC")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def get_lotes() -> list:
        """Retorna lista de lotes distintos com contagem."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("""
            SELECT lote,
                   COUNT(*) as total,
                   SUM(CASE WHEN status='pendente' THEN 1 ELSE 0 END) as pendentes,
                   MIN(created_at) as created_at
            FROM prospects
            GROUP BY lote
            ORDER BY MIN(created_at) ASC
        """)
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def get_by_id(pid: int) -> dict:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM prospects WHERE id=?", (pid,))
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def get_by_phone(phone: str) -> dict:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM prospects WHERE phone=?", (phone,))
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def update_status(pid: int, status: str) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE prospects SET status=? WHERE id=?",
            (status, pid)
        )
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok

    @staticmethod
    def mark_sent(pid: int) -> bool:
        """Incrementa tentativas, atualiza ultimo_envio e status=enviado."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE prospects SET tentativas=tentativas+1, "
            "ultimo_envio=CURRENT_TIMESTAMP, status='enviado' WHERE id=?",
            (pid,)
        )
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok

    @staticmethod
    def set_em_conversa(phone: str) -> bool:
        """Muda para em_conversa quando o prospecto responde (trigger do pipeline)."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE prospects SET status='em_conversa' WHERE phone=? AND status IN ('pendente','enviado')",
            (phone,)
        )
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok

    @staticmethod
    def get_pending_followup(horas: int = 24) -> list:
        """Prospectos enviados há mais de X horas sem resposta (tentativas < 2)."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("""
            SELECT * FROM prospects
            WHERE status='enviado'
              AND tentativas < 2
              AND (julianday('now') - julianday(ultimo_envio)) * 24 >= ?
        """, (horas,))
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def set_antes_depois(pid: int, img_antes: str, img_depois: str) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE prospects SET abordagem='antes_depois', img_antes=?, img_depois=? WHERE id=?",
            (img_antes, img_depois, pid)
        )
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok

    @staticmethod
    def delete(pid: int) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("DELETE FROM prospects WHERE id=?", (pid,))
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok



# ── Portfólio / Galeria ──────────────────────────────────────────────────────
def init_portfolio_db():
    """Tabela de portfólio — imagens enviadas ao cliente que podem ser exibidas."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS portfolio (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            image_url TEXT NOT NULL,
            categoria TEXT DEFAULT 'geral',
            descricao TEXT,
            ativo INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()


class Portfolio:
    """Galeria de portfólio exibida a clientes quando solicitado."""

    @staticmethod
    def add(image_url: str, categoria: str = "geral", descricao: str = "") -> dict:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "INSERT INTO portfolio (image_url, categoria, descricao) VALUES (?,?,?)",
            (image_url, categoria.strip() or "geral", descricao.strip())
        )
        conn.commit()
        pid = c.lastrowid
        conn.close()
        return {"id": pid, "image_url": image_url, "categoria": categoria}

    @staticmethod
    def get_all(ativo_only: bool = False) -> list:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        if ativo_only:
            c.execute("SELECT * FROM portfolio WHERE ativo=1 ORDER BY created_at DESC")
        else:
            c.execute("SELECT * FROM portfolio ORDER BY created_at DESC")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def get_sample(categoria: str = None, limit: int = 3) -> list:
        """Busca amostras aleatórias do portfólio ativo (para enviar ao cliente)."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        if categoria:
            c.execute(
                "SELECT * FROM portfolio WHERE ativo=1 AND categoria=? ORDER BY RANDOM() LIMIT ?",
                (categoria, limit)
            )
        else:
            c.execute(
                "SELECT * FROM portfolio WHERE ativo=1 ORDER BY RANDOM() LIMIT ?",
                (limit,)
            )
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def set_ativo(pid: int, ativo: bool) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("UPDATE portfolio SET ativo=? WHERE id=?", (1 if ativo else 0, pid))
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok

    @staticmethod
    def delete(pid: int) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("DELETE FROM portfolio WHERE id=?", (pid,))
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok


# ── Configuração de Preços ───────────────────────────────────────────────────
def init_pricing_db():
    """Tabela de configuração de preços (chave-valor)."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS pricing_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    # Defaults
    defaults = [
        ("base_price", "50"),
        ("min_price", "30"),
        ("absolute_min_price", "20"),
        ("bulk_threshold", "5"),
        ("bulk_discount_pct", "10"),
        ("video_base_price", "50"),
        ("pix_key", "ksoares1401@gmail.com"),
    ]
    for k, v in defaults:
        c.execute(
            "INSERT OR IGNORE INTO pricing_config (key, value) VALUES (?, ?)", (k, v)
        )
    conn.commit()
    conn.close()


class PricingConfig:
    """Configuração de preços — lida/gravada no banco."""

    @staticmethod
    def get_all() -> dict:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT key, value FROM pricing_config")
        result = {r["key"]: r["value"] for r in c.fetchall()}
        conn.close()
        return result

    @staticmethod
    def get(key: str, default=None):
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT value FROM pricing_config WHERE key=?", (key,))
        row = c.fetchone()
        conn.close()
        return row[0] if row else default

    @staticmethod
    def set(key: str, value: str) -> None:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('''
            INSERT INTO pricing_config (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
        ''', (key, str(value)))
        conn.commit()
        conn.close()

    @staticmethod
    def set_many(data: dict) -> None:
        conn = sqlite3.connect(DB_PATH)
        for k, v in data.items():
            conn.execute('''
                INSERT INTO pricing_config (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
            ''', (k, str(v)))
        conn.commit()
        conn.close()


# ── LGPD / Opt-out ───────────────────────────────────────────────────────────
def init_optout_db():
    """Tabela de opt-out LGPD — phones que pediram para sair."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS optout (
            phone TEXT PRIMARY KEY,
            opted_out_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reason TEXT
        )
    ''')
    conn.commit()
    conn.close()


class Optout:
    """Gerencia opt-outs LGPD."""

    @staticmethod
    def is_opted_out(phone: str) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT 1 FROM optout WHERE phone=?", (phone,))
        found = c.fetchone() is not None
        conn.close()
        return found

    @staticmethod
    def register(phone: str, reason: str = "") -> None:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('''
            INSERT INTO optout (phone, opted_out_at, reason)
            VALUES (?, CURRENT_TIMESTAMP, ?)
            ON CONFLICT(phone) DO UPDATE SET opted_out_at=CURRENT_TIMESTAMP, reason=excluded.reason
        ''', (phone, reason))
        conn.commit()
        conn.close()

    @staticmethod
    def remove(phone: str) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("DELETE FROM optout WHERE phone=?", (phone,))
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok

    @staticmethod
    def get_all() -> list:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT phone, opted_out_at, reason FROM optout ORDER BY opted_out_at DESC")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows


# ── Log de Auditoria ─────────────────────────────────────────────────────────
def init_audit_db():
    """Tabela de log de auditoria para todas as ações relevantes."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,
            actor TEXT DEFAULT 'system',
            phone TEXT,
            details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute("CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at)")
    conn.commit()
    conn.close()


class AuditLog:
    """Log imutável de ações do sistema."""

    @staticmethod
    def log(action: str, actor: str = "system", phone: str = None, details: dict = None) -> None:
        try:
            conn = sqlite3.connect(DB_PATH)
            conn.execute(
                "INSERT INTO audit_log (action, actor, phone, details) VALUES (?,?,?,?)",
                (action, actor, phone, json.dumps(details or {}))
            )
            conn.commit()
            conn.close()
        except Exception:
            pass  # auditoria nunca bloqueia o fluxo

    @staticmethod
    def get_recent(limit: int = 100, action_filter: str = None, phone_filter: str = None) -> list:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        conditions = []
        params = []
        if action_filter:
            conditions.append("action LIKE ?")
            params.append(f"%{action_filter}%")
        if phone_filter:
            conditions.append("phone=?")
            params.append(phone_filter)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(limit)
        c.execute(f"SELECT * FROM audit_log {where} ORDER BY created_at DESC LIMIT ?", params)
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows


# ── Relatórios Financeiros (métodos extras em Card) ─────────────────────────

def card_get_revenue_by_period(days: int = 30) -> list:
    """Receita agrupada por dia nos últimos N dias."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("""
        SELECT DATE(updated_at) as dia, COALESCE(SUM(valor),0) as receita, COUNT(*) as pedidos
        FROM cards
        WHERE status='fechado' AND cobrado=1
          AND updated_at >= DATE('now', ? || ' days')
        GROUP BY dia
        ORDER BY dia ASC
    """, (f"-{days}",))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows


def card_get_avg_delivery_hours() -> float:
    """Média de horas entre criação e fechamento do card."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        SELECT AVG((julianday(updated_at) - julianday(created_at)) * 24)
        FROM cards WHERE status='fechado'
    """)
    row = c.fetchone()
    conn.close()
    val = row[0] if row and row[0] is not None else 0.0
    return round(val, 1)


def card_get_revenue_by_category() -> list:
    """Receita agrupada por categoria (palavra-chave do prompt)."""
    _cats = {
        "produto": ["produto", "produt", "item", "mercadoria"],
        "moda":    ["roupa", "moda", "vestido", "camisa", "calcado", "sapato", "tenis"],
        "alimento":["comida", "aliment", "cardapio", "restaurante", "lanche", "pizza"],
        "banner":  ["banner", "flyer", "panfleto", "capa", "post", "arte"],
    }
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT prompt, valor FROM cards WHERE status='fechado' AND cobrado=1")
    rows = c.fetchall()
    conn.close()

    result = {cat: {"categoria": cat, "receita": 0, "pedidos": 0} for cat in _cats}
    result["outros"] = {"categoria": "outros", "receita": 0, "pedidos": 0}

    for row in rows:
        prompt = (row["prompt"] or "").lower()
        val    = row["valor"] or 0
        matched = False
        for cat, keywords in _cats.items():
            if any(kw in prompt for kw in keywords):
                result[cat]["receita"]  += val
                result[cat]["pedidos"]  += 1
                matched = True
                break
        if not matched:
            result["outros"]["receita"] += val
            result["outros"]["pedidos"] += 1

    return [v for v in result.values() if v["pedidos"] > 0]


def card_get_funnel() -> dict:
    """Funil de conversão: total de clientes em cada etapa."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT status, COUNT(*) as n FROM cards GROUP BY status")
    rows = {r["status"]: r["n"] for r in c.fetchall()}
    conn.close()
    total = sum(rows.values())
    return {
        "total": total,
        "pronto": rows.get("pronto", 0),
        "ajuste": rows.get("ajuste", 0),
        "entregue": rows.get("entregue", 0),
        "aguardando_pagamento": rows.get("aguardando_pagamento", 0),
        "fechado": rows.get("fechado", 0),
    }


# ── Pós-Vendas (leads B2B para venda do sistema de IA) ──────────────────────
def init_pos_vendas_db():
    """Clientes que demonstraram interesse em ter o sistema de IA no próprio negócio."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS pos_vendas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL UNIQUE,
            nome TEXT,
            interesse_msg TEXT,
            status TEXT DEFAULT 'interesse',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()


class PosVendas:
    """Lead B2B: cliente quer ter o sistema de IA no próprio negócio."""

    STATUSES = ("interesse", "em_negociacao", "fechado", "perdido")

    @staticmethod
    def create(phone: str, nome: str = "", interesse_msg: str = "") -> dict:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''
            INSERT INTO pos_vendas (phone, nome, interesse_msg)
            VALUES (?, ?, ?)
            ON CONFLICT(phone) DO UPDATE SET
                nome          = excluded.nome,
                interesse_msg = excluded.interesse_msg,
                status        = 'interesse',
                updated_at    = CURRENT_TIMESTAMP
        ''', (phone, nome, interesse_msg[:300]))
        conn.commit()
        pid = c.lastrowid
        conn.close()
        return {"id": pid, "phone": phone, "nome": nome, "status": "interesse"}

    @staticmethod
    def get_all() -> list:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM pos_vendas ORDER BY updated_at DESC")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def get_by_phone(phone: str) -> dict | None:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM pos_vendas WHERE phone=?", (phone,))
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def set_status(phone: str, status: str) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE pos_vendas SET status=?, updated_at=CURRENT_TIMESTAMP WHERE phone=?",
            (status, phone)
        )
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok

    @staticmethod
    def delete(phone: str) -> bool:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("DELETE FROM pos_vendas WHERE phone=?", (phone,))
        conn.commit()
        ok = c.rowcount > 0
        conn.close()
        return ok


# ── Follow-up de conversas abandonadas ──────────────────────────────────────

def init_followup_db():
    """Tabela de controle de follow-ups enviados."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS followup_control (
            phone        TEXT PRIMARY KEY,
            state        TEXT,          -- estado em que o follow-up foi enviado
            count        INTEGER DEFAULT 0,
            last_sent_at TIMESTAMP,
            updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()


class FollowUp:
    """Controla o envio de follow-ups para conversas paradas."""

    # Estados que merecem follow-up e a mensagem para cada um
    # {state: (mensagem_1, mensagem_2)}  — até 2 tentativas por fase
    MESSAGES: dict[str, tuple[str, str]] = {
        "BRIEFING": (
            "Oi{nome}! Ainda posso te ajudar com aquela imagem? Se tiver alguma dúvida é só falar.",
            "Só passando pra saber se ainda tem interesse. Qualquer coisa estou por aqui!",
        ),
        "ORCAMENTO": (
            "Oi{nome}! Vi que ficou com o orçamento em aberto. Ainda tem interesse? Posso tirar qualquer dúvida.",
            "Última vez que passo por aqui — se quiser retomar é só me chamar, a oferta continua válida.",
        ),
        "ENTREGA": (
            "Oi{nome}! Queria saber se viu a imagem que enviei. O que achou?",
            "Só confirmando que recebeu a imagem. Se quiser algum ajuste é gratuito, pode pedir!",
        ),
        "AJUSTE": (
            "Oi{nome}! Só passando pra saber se viu o retorno sobre o ajuste. Ficou alguma dúvida?",
            "Qualquer coisa que precisar ajustar ainda é só me chamar!",
        ),
        "AGUARDANDO_PAGAMENTO": (
            "Oi{nome}! Só lembrando que o Pix está pendente para eu liberar a versão final sem marca d'água.",
            "Última lembrança do pagamento — quando quiser acertar é só me chamar!",
        ),
    }

    @staticmethod
    def get(phone: str) -> dict | None:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM followup_control WHERE phone=?", (phone,))
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def record(phone: str, state: str) -> None:
        """Registra que um follow-up foi enviado para este número/estado."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        existing = conn.execute(
            "SELECT state, count FROM followup_control WHERE phone=?", (phone,)
        ).fetchone()

        if existing and existing[0] == state:
            # Mesmo estado → incrementa contador
            c.execute(
                "UPDATE followup_control SET count=count+1, last_sent_at=CURRENT_TIMESTAMP, "
                "updated_at=CURRENT_TIMESTAMP WHERE phone=?",
                (phone,)
            )
        else:
            # Estado diferente → reinicia
            c.execute('''
                INSERT INTO followup_control (phone, state, count, last_sent_at)
                VALUES (?, ?, 1, CURRENT_TIMESTAMP)
                ON CONFLICT(phone) DO UPDATE SET
                    state=excluded.state, count=1,
                    last_sent_at=CURRENT_TIMESTAMP,
                    updated_at=CURRENT_TIMESTAMP
            ''', (phone, state))

        conn.commit()
        conn.close()

    @staticmethod
    def reset(phone: str) -> None:
        """Remove o controle de follow-up (cliente voltou a conversar)."""
        conn = sqlite3.connect(DB_PATH)
        conn.execute("DELETE FROM followup_control WHERE phone=?", (phone,))
        conn.commit()
        conn.close()

    @staticmethod
    def get_stalled_conversations(
        idle_hours: float = 2.0,
        max_attempts: int = 2,
    ) -> list[dict]:
        """
        Retorna conversas paradas que merecem follow-up.

        Critérios:
          - Última mensagem é do cliente (não do agente)
          - Paradas há pelo menos idle_hours
          - Estado é um dos que têm follow-up definido
          - Ainda não esgotou max_attempts neste estado
          - Bot não está pausado para esse número
          - Número não está em opt-out
        """
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        states = ", ".join(f"'{s}'" for s in FollowUp.MESSAGES)

        c.execute(f"""
            SELECT
                cv.phone,
                cv.state,
                cv.message        AS last_message,
                cv.role           AS last_role,
                cv.created_at     AS last_at,
                COALESCE(cp.nome, '')        AS nome,
                COALESCE(fc.count, 0)        AS followup_count,
                COALESCE(fc.state, '')       AS followup_state,
                fc.last_sent_at              AS last_followup_at
            FROM conversations cv
            -- última mensagem de cada número
            INNER JOIN (
                SELECT phone, MAX(id) AS max_id
                FROM conversations
                GROUP BY phone
            ) last ON last.phone = cv.phone AND last.max_id = cv.id
            LEFT JOIN client_profiles cp ON cp.phone = cv.phone
            LEFT JOIN followup_control fc ON fc.phone = cv.phone
            LEFT JOIN bot_control      bc ON bc.phone = cv.phone
            LEFT JOIN optout           oo ON oo.phone = cv.phone
            WHERE
                cv.state IN ({states})
                AND cv.role = 'cliente'
                AND (julianday('now') - julianday(cv.created_at)) * 24 >= ?
                AND (bc.paused IS NULL OR bc.paused = 0)
                AND oo.phone IS NULL
                AND (
                    fc.phone IS NULL
                    OR fc.state != cv.state
                    OR (
                        fc.count < ?
                        AND (julianday('now') - julianday(fc.last_sent_at)) * 24 >= 20
                    )
                )
        """, (idle_hours, max_attempts))

        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def build_message(state: str, nome: str, attempt: int) -> str:
        """Retorna a mensagem de follow-up para o estado e tentativa (1 ou 2)."""
        templates = FollowUp.MESSAGES.get(state)
        if not templates:
            return ""
        idx = min(attempt, len(templates)) - 1
        nome_fmt = f" {nome}" if nome else ""
        return templates[idx].format(nome=nome_fmt)


# ── Teste A/B de mensagens ───────────────────────────────────────────────────

def init_ab_db():
    """Cria as tabelas de variantes e atribuições para testes A/B."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS ab_variants (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            experiment   TEXT NOT NULL,
            variant_key  TEXT NOT NULL,
            label        TEXT NOT NULL,
            text         TEXT NOT NULL,
            active       INTEGER DEFAULT 1,
            created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(experiment, variant_key)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS ab_assignments (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            phone        TEXT NOT NULL,
            experiment   TEXT NOT NULL,
            variant_key  TEXT NOT NULL,
            outcome      TEXT DEFAULT NULL,   -- NULL=pendente, 'won', 'lost'
            created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            resolved_at  TIMESTAMP,
            UNIQUE(phone, experiment)
        )
    ''')
    c.execute("CREATE INDEX IF NOT EXISTS idx_ab_exp ON ab_variants(experiment)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_ab_assign ON ab_assignments(phone, experiment)")
    conn.commit()
    conn.close()
    ABTest.seed_defaults()


class ABTest:
    """
    Teste A/B de mensagens do bot.

    Experimentos registrados:
      • free_offer_framing    — como apresentar o teste grátis para leads de ads com múltiplas fotos
      • briefing_opener       — primeira mensagem ao entrar no briefing
      • orcamento_apresentacao — como apresentar o preço
      • objecao_preco_1       — primeira resposta a objeção de preço

    Ciclo de vida:
      1. get_variant(phone, experiment) → atribui e retorna a variante (consistente por client)
      2. record_outcome(phone, 'won')   → card fechado com sucesso
         record_outcome(phone, 'lost')  → follow-up esgotado / conversa abandonada
      3. _auto_prune() roda após cada outcome → desativa variantes ruins automaticamente
    """

    DEFAULT_VARIANTS: dict[str, list[tuple[str, str, str]]] = {
        # (variant_key, label, text)
        "abertura_primeiro_contato": [
            (
                "acolhedor",
                "Acolhedor e caloroso",
                (
                    "AB_HINT: Primeira mensagem ao cliente. Seja CALOROSO e ACOLHEDOR — "
                    "mostre genuinamente que ficou feliz com o contato. Comece com a saudação "
                    "do horário (já fornecida). Reaja em 1 frase curta ao que a pessoa disse "
                    "e pergunte como pode chamá-la. Sem discurso de vendas. Máximo 2 linhas."
                ),
            ),
            (
                "direto_simpatico",
                "Direto e simpático",
                (
                    "AB_HINT: Primeira mensagem ao cliente. Seja DIRETO e SIMPÁTICO — leve, "
                    "sem rodeios. Comece com a saudação do horário (já fornecida). Reaja em "
                    "1 frase ao que a pessoa disse e já pergunte o nome dela pra personalizar "
                    "o atendimento. Máximo 2 linhas."
                ),
            ),
            (
                "gancho_curiosidade",
                "Gancho de curiosidade",
                (
                    "AB_HINT: Primeira mensagem ao cliente. Desperte CURIOSIDADE sobre o que "
                    "a ImagenAI faz (fotos profissionais que vendem mais) sem entregar tudo. "
                    "Comece com a saudação do horário (já fornecida). Reaja em 1 frase ao que "
                    "a pessoa disse, crie um gancho e pergunte o nome dela. Máximo 2 linhas."
                ),
            ),
        ],
        "free_offer_framing": [
            (
                "presente",
                "Presente exclusivo",
                (
                    "a *primeira foto é um presente nosso* — você vê o resultado antes de qualquer compromisso. "
                    "Se gostar, a gente continua com as outras {restantes} por R$ {price} cada "
                    "(total R$ {total}).\n\nMe manda uma foto do produto! 📷"
                ),
            ),
            (
                "teste_sem_risco",
                "Sem risco nenhum",
                (
                    "*sem risco nenhum:* você testa de graça, vê se gosta, e só paga pelas outras "
                    "{restantes} foto(s) (R$ {price} cada) se quiser continuar.\n\nMe manda a foto! 📷"
                ),
            ),
            (
                "prova_social",
                "Prova social",
                (
                    "vários clientes começaram assim — *primeira foto 100% grátis* pra você ver o padrão "
                    "do trabalho. Se gostar, a gente continua com as outras {restantes} por R$ {price}/foto "
                    "(R$ {total} no total).\n\nManda a foto! 📷"
                ),
            ),
        ],
        "briefing_opener": [
            (
                "dor_negocio",
                "Pergunta sobre a dor",
                (
                    "AB_HINT: Ao iniciar o briefing, faça UMA pergunta sobre a DOR atual do negócio — "
                    "algo como 'Como você usa as fotos hoje? O que te incomoda no visual atual?' — "
                    "antes de pedir a foto ou entrar nos detalhes técnicos."
                ),
            ),
            (
                "direto_ao_pedido",
                "Direto ao pedido",
                (
                    "AB_HINT: Ao iniciar o briefing, vá direto ao ponto — peça a foto e os detalhes "
                    "do que o cliente quer criar. Seja objetivo e energético: 'Ótimo! Me manda a foto "
                    "do produto que você quer editar.'"
                ),
            ),
        ],
        "orcamento_apresentacao": [
            (
                "comparacao_mercado",
                "Comparação com mercado",
                (
                    "AB_HINT: Ao apresentar o orçamento, compare com o mercado — "
                    "'Fotógrafo cobra R$ 500+, agência R$ 3.000/mês — aqui você tem o mesmo resultado "
                    "por R$ {price}.' Mostre o custo-benefício antes de dizer o valor."
                ),
            ),
            (
                "urgencia_agenda",
                "Urgência de agenda",
                (
                    "AB_HINT: Ao apresentar o orçamento, crie urgência real — "
                    "'Estou com a agenda bem puxada essa semana, mas consigo encaixar você ainda hoje "
                    "por R$ {price}.' Use o prazo como gatilho."
                ),
            ),
            (
                "roi_claro",
                "ROI claro",
                (
                    "AB_HINT: Ao apresentar o orçamento, mostre o retorno financeiro — "
                    "'São R$ {price} por imagem que pode dobrar o clique nos seus anúncios. "
                    "Se vender 1 produto a mais já pagou.' Faça o cliente calcular o ROI."
                ),
            ),
        ],
        "objecao_preco_1": [
            (
                "feel_felt_found",
                "Feel-Felt-Found",
                (
                    "AB_HINT: Na primeira objeção de preço, use Feel-Felt-Found — "
                    "'Entendo que parece muito. Outros clientes pensaram a mesma coisa, mas depois "
                    "de ver o retorno nas vendas disseram que valeu cada centavo.' "
                    "Seja empático antes de justificar o valor."
                ),
            ),
            (
                "takeaway",
                "Takeaway (recuo estratégico)",
                (
                    "AB_HINT: Na primeira objeção de preço, use takeaway suave — "
                    "concorde que pode não ser pra todo mundo, mas reforce que o primeiro é grátis "
                    "então o risco é zero. 'Tudo bem! O que você tem a perder testando de graça?'"
                ),
            ),
        ],
    }

    @staticmethod
    def seed_defaults() -> None:
        """Garante que todas as variantes padrão existam no banco (não sobrescreve)."""
        conn = sqlite3.connect(DB_PATH)
        for exp, variants in ABTest.DEFAULT_VARIANTS.items():
            for vk, label, text in variants:
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO ab_variants (experiment, variant_key, label, text) "
                        "VALUES (?, ?, ?, ?)",
                        (exp, vk, label, text),
                    )
                except Exception:
                    pass
        conn.commit()
        conn.close()

    @staticmethod
    def get_variant(phone: str, experiment: str) -> dict | None:
        """
        Retorna {variant_key, label, text} para este phone+experimento.
        Se já houver atribuição, reutiliza. Caso contrário, atribui deterministicamente.
        Retorna None se não houver variante ativa para este experimento.
        """
        import hashlib
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        # Verifica atribuição existente
        c.execute(
            "SELECT variant_key FROM ab_assignments WHERE phone=? AND experiment=?",
            (phone, experiment),
        )
        row = c.fetchone()
        if row:
            variant_key = row[0]
        else:
            # Busca variantes ativas
            c.execute(
                "SELECT variant_key FROM ab_variants WHERE experiment=? AND active=1 ORDER BY variant_key",
                (experiment,),
            )
            variants = [r[0] for r in c.fetchall()]
            if not variants:
                conn.close()
                return None
            # Atribuição determinística por hash (consistente entre chamadas)
            h = int(hashlib.md5(f"{phone}:{experiment}".encode()).hexdigest(), 16)
            variant_key = variants[h % len(variants)]
            # Salva atribuição
            try:
                c.execute(
                    "INSERT OR IGNORE INTO ab_assignments (phone, experiment, variant_key) "
                    "VALUES (?, ?, ?)",
                    (phone, experiment, variant_key),
                )
                conn.commit()
            except Exception:
                pass

        # Retorna dados da variante
        c.execute(
            "SELECT variant_key, label, text FROM ab_variants WHERE experiment=? AND variant_key=?",
            (experiment, variant_key),
        )
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def record_outcome(phone: str, outcome: str) -> int:
        """
        Registra 'won' ou 'lost' para todas as atribuições pendentes deste phone.
        Dispara _auto_prune() após cada registro.
        Retorna quantas atribuições foram resolvidas.
        """
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE ab_assignments SET outcome=?, resolved_at=CURRENT_TIMESTAMP "
            "WHERE phone=? AND outcome IS NULL",
            (outcome, phone),
        )
        n = c.rowcount
        conn.commit()
        conn.close()
        if n > 0:
            try:
                ABTest._auto_prune()
            except Exception:
                pass
        return n

    @staticmethod
    def _auto_prune() -> None:
        """
        Desativa variantes com performance ruim.
        Critério: ≥15 usos resolvidos E taxa de vitória < 30% da melhor variante do mesmo experimento.
        Nunca desativa a última variante ativa de um experimento.
        """
        from collections import defaultdict

        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("""
            SELECT v.experiment, v.variant_key,
                   COUNT(a.id)                                                    AS total,
                   SUM(CASE WHEN a.outcome = 'won'  THEN 1 ELSE 0 END)           AS wins,
                   SUM(CASE WHEN a.outcome IS NOT NULL THEN 1 ELSE 0 END)        AS resolved
            FROM ab_variants v
            LEFT JOIN ab_assignments a
                   ON a.experiment = v.experiment AND a.variant_key = v.variant_key
            WHERE v.active = 1
            GROUP BY v.experiment, v.variant_key
        """)
        rows = [dict(r) for r in c.fetchall()]
        conn.close()

        by_exp: dict[str, list] = defaultdict(list)
        for r in rows:
            by_exp[r["experiment"]].append(r)

        to_deactivate = []
        for exp, variants in by_exp.items():
            if len(variants) < 2:
                continue  # mantém ao menos 1 variante ativa

            # Calcula win_rate só para variantes com ≥15 usos resolvidos
            for v in variants:
                res = v["resolved"] or 0
                v["win_rate"] = (v["wins"] / res) if res >= 15 else None

            mature = [v for v in variants if v["win_rate"] is not None]
            if len(mature) < 2:
                continue

            best_rate = max(v["win_rate"] for v in mature)
            if best_rate <= 0:
                continue

            for v in mature:
                if v["win_rate"] < best_rate * 0.30:
                    to_deactivate.append((exp, v["variant_key"]))

        if to_deactivate:
            conn2 = sqlite3.connect(DB_PATH)
            for exp, vk in to_deactivate:
                conn2.execute(
                    "UPDATE ab_variants SET active=0 WHERE experiment=? AND variant_key=?",
                    (exp, vk),
                )
            conn2.commit()
            conn2.close()

    @staticmethod
    def get_stats() -> list:
        """
        Retorna estatísticas completas de todos os experimentos e variantes.
        Cada item: {experiment, variant_key, label, active, total, wins, losses, pending, win_rate}
        """
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("""
            SELECT
                v.experiment,
                v.variant_key,
                v.label,
                v.active,
                COUNT(a.id)                                              AS total,
                SUM(CASE WHEN a.outcome = 'won'  THEN 1 ELSE 0 END)     AS wins,
                SUM(CASE WHEN a.outcome = 'lost' THEN 1 ELSE 0 END)     AS losses,
                SUM(CASE WHEN a.outcome IS NULL  THEN 1 ELSE 0 END)     AS pending
            FROM ab_variants v
            LEFT JOIN ab_assignments a
                   ON a.experiment = v.experiment AND a.variant_key = v.variant_key
            GROUP BY v.experiment, v.variant_key
            ORDER BY v.experiment, v.variant_key
        """)
        rows = [dict(r) for r in c.fetchall()]
        conn.close()

        for r in rows:
            resolved = (r["wins"] or 0) + (r["losses"] or 0)
            r["win_rate"] = round((r["wins"] or 0) / resolved * 100, 1) if resolved > 0 else None

        return rows


# ── Configuração de Lote (imagem + mensagem compartilhada) ──────────────────

def init_lote_config_db():
    """Tabela para armazenar imagens (antes/depois) e mensagem customizada por lote."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS lote_config (
            lote        TEXT PRIMARY KEY,
            img_path    TEXT DEFAULT '',
            img_path_2  TEXT DEFAULT '',
            mensagem    TEXT DEFAULT '',
            updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    # Migração: adiciona img_path_2 se a tabela já existia sem ela
    try:
        c.execute("ALTER TABLE lote_config ADD COLUMN img_path_2 TEXT DEFAULT ''")
    except Exception:
        pass  # coluna já existe
    conn.commit()
    conn.close()


class LoteConfig:
    """Imagens (antes + depois) e mensagem customizada associadas a um lote de prospectos."""

    @staticmethod
    def set(lote: str, img_path: str = None, img_path_2: str = None, mensagem: str = None) -> None:
        """Atualiza apenas os campos passados (None = mantém valor atual)."""
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT img_path, img_path_2, mensagem FROM lote_config WHERE lote=?", (lote,))
        row = c.fetchone()
        cur_img  = (row[0] if row else "") or ""
        cur_img2 = (row[1] if row else "") or ""
        cur_msg  = (row[2] if row else "") or ""
        new_img  = img_path   if img_path   is not None else cur_img
        new_img2 = img_path_2 if img_path_2 is not None else cur_img2
        new_msg  = mensagem   if mensagem   is not None else cur_msg
        conn.execute('''
            INSERT INTO lote_config (lote, img_path, img_path_2, mensagem, updated_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(lote) DO UPDATE SET
                img_path   = excluded.img_path,
                img_path_2 = excluded.img_path_2,
                mensagem   = excluded.mensagem,
                updated_at = CURRENT_TIMESTAMP
        ''', (lote, new_img, new_img2, new_msg))
        conn.commit()
        conn.close()

    @staticmethod
    def get(lote: str) -> dict:
        """Retorna {img_path, img_path_2, mensagem} para o lote, ou defaults vazios."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT img_path, img_path_2, mensagem FROM lote_config WHERE lote=?", (lote,))
        row = c.fetchone()
        conn.close()
        if row:
            return {
                "img_path":   row["img_path"]   or "",
                "img_path_2": row["img_path_2"] or "",
                "mensagem":   row["mensagem"]   or "",
            }
        return {"img_path": "", "img_path_2": "", "mensagem": ""}

    @staticmethod
    def clear_image(lote: str, slot: int = 1) -> None:
        """Remove a imagem do slot 1 (antes) ou 2 (depois)."""
        conn = sqlite3.connect(DB_PATH)
        col = "img_path" if slot == 1 else "img_path_2"
        conn.execute(f"UPDATE lote_config SET {col}='', updated_at=CURRENT_TIMESTAMP WHERE lote=?", (lote,))
        conn.commit()
        conn.close()

    @staticmethod
    def get_all() -> list:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM lote_config ORDER BY updated_at DESC")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows


# Inicializa DB na importação
init_db()
init_conversations_db()
init_client_profiles_db()
init_bot_control_db()
init_prospects_db()
init_portfolio_db()
init_pricing_db()
init_optout_db()
init_audit_db()
init_pos_vendas_db()
init_followup_db()
init_ab_db()
init_lote_config_db()
