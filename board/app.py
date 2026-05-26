# -*- coding: utf-8 -*-
"""
Board API — Kanban local, dashboard e histórico de conversas.

Responsabilidades:
  • servir o dashboard
  • gerenciar os cards (pronto → ajuste → entregue)
  • receber o UPLOAD LOCAL da imagem gerada (arquivo, não URL)
  • enviar a imagem pronta ao cliente pelo WhatsApp (Z-API, best-effort)
  • expor o histórico de conversas para o monitor
"""

import sys
import math
import csv
import io
import asyncio
import random
import shutil
import logging
from pathlib import Path
from datetime import datetime

from fastapi import FastAPI, HTTPException, UploadFile, File, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from typing import Optional

# Garante que o pacote raiz esteja no path (para importar integrations.*)
sys.path.insert(0, str(Path(__file__).parent.parent))

from .models import (
    Card, Conversation, ClientProfile, Prospect, BotControl,
    Portfolio, PricingConfig, Optout, AuditLog, PosVendas, ABTest, LoteConfig,
    card_get_revenue_by_period, card_get_avg_delivery_hours,
    card_get_revenue_by_category, card_get_funnel,
)

logger = logging.getLogger("board")

# ── Diretórios ─────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB

# ── Z-API (envio da imagem ao cliente) — opcional / best-effort ────────────
try:
    from integrations.zapi import ZAPIClient
    zapi = ZAPIClient()
    ZAPI_CONFIGURED = bool(zapi.instance_id and zapi.instance_token)
except Exception as e:  # pragma: no cover
    zapi = None
    ZAPI_CONFIGURED = False
    logger.warning(f"[BOARD] Z-API indisponível: {e}")

app = FastAPI(title="ImagenAI Board")

# Servir as imagens enviadas em /uploads/<arquivo>
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")


# ── Marca d'água ────────────────────────────────────────────────────────────
def _apply_watermark(src: Path) -> Path:
    """
    Aplica marca d'água diagonal semi-transparente na imagem.
    Retorna o path da nova imagem (prefixo 'wm_').
    """
    from PIL import Image, ImageDraw, ImageFont

    img = Image.open(src).convert("RGBA")
    w, h = img.size

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Tenta carregar fonte do sistema; usa default se não encontrar
    font = None
    font_size = max(28, w // 18)
    for font_name in ["arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "arial.ttf"]:
        try:
            font = ImageFont.truetype(font_name, size=font_size)
            break
        except Exception:
            pass
    if font is None:
        font = ImageFont.load_default()

    text = "PRÉVIA — ImagenAI"
    # Branco com sombra escura — aparece em fundos claros E escuros
    text_color   = (255, 255, 255, 140)  # branco ~55% opacidade
    shadow_color = (0,   0,   0,  110)   # sombra ~43% opacidade

    # Calcula tamanho do texto
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    # Espaçamento reduzido → grade mais densa (chata, mas não bloqueia detalhes)
    spacing_x = tw + 40
    spacing_y = th + 35

    # Cria layer rotacionado para marca d'água diagonal
    angle = 30
    layer = Image.new("RGBA", (w * 3, h * 3), (0, 0, 0, 0))
    ldraw = ImageDraw.Draw(layer)
    for yi in range(-h, h * 3, spacing_y):
        for xi in range(-w, w * 3, spacing_x):
            # sombra deslocada (+2,+2) → texto legível em qualquer fundo
            ldraw.text((xi + 2, yi + 2), text, fill=shadow_color, font=font)
            ldraw.text((xi,     yi    ), text, fill=text_color,   font=font)

    layer = layer.rotate(angle, expand=False)
    # Recorta para tamanho original centralizado
    cx = (layer.width - w) // 2
    cy = (layer.height - h) // 2
    layer = layer.crop((cx, cy, cx + w, cy + h))

    watermarked = Image.alpha_composite(img, layer).convert("RGB")

    wm_path = src.parent / f"wm_{src.name}"
    watermarked.save(wm_path, quality=92)
    logger.info(f"[WATERMARK] Gerada: {wm_path.name}")
    return wm_path


# ── Schemas ────────────────────────────────────────────────────────────────
class CardCreate(BaseModel):
    phone: str
    cliente_nome: str
    imagem_referencia_url: str
    prompt: str


class CardAjuste(BaseModel):
    feedback: str
    novo_prompt: str


class ProspectCreate(BaseModel):
    phone: str
    nome: str
    negocio: str
    notas: Optional[str] = ""
    lote: Optional[str] = ""


class ManualMessage(BaseModel):
    phone: str
    text: str


class LoteConfigUpdate(BaseModel):
    mensagem: Optional[str] = ""


class ScrapeRequest(BaseModel):
    cidade: str
    nicho: str
    lote: Optional[str] = ""
    max: int = 50
    keep_chains: bool = False


# ── Cards ──────────────────────────────────────────────────────────────────
@app.post("/api/cards")
def create_card(data: CardCreate):
    """Cria um card novo (agentes deixam 'pronto para gerar')."""
    return Card.create(data.phone, data.cliente_nome,
                        data.imagem_referencia_url, data.prompt)


@app.get("/api/cards/{card_id}")
def get_card(card_id: int):
    card = Card.get_by_id(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card não encontrado")
    return card


@app.get("/api/cards/phone/{phone}")
def get_card_by_phone(phone: str):
    card = Card.get_by_phone(phone)
    if not card:
        raise HTTPException(status_code=404, detail="Nenhum card para este cliente")
    return card


# Mapeia status do card (coluna do kanban) → estado da conversa do bot
_STATUS_TO_STATE = {
    "pronto":               "PRODUCAO",
    "ajuste":               "AJUSTE",
    "entregue":             "ENTREGA",
    "aguardando_pagamento": "AGUARDANDO_PAGAMENTO",
    "fechado":              "FECHADO",
    "pos_vendas":           "POS_VENDAS",
}
_STATUS_LABEL = {
    "pronto":               "Pronto para gerar",
    "ajuste":               "Em ajuste",
    "entregue":             "Entregue",
    "aguardando_pagamento": "Aguardando pagamento",
    "fechado":              "Finalizado",
    "pos_vendas":           "Pós-vendas",
}


class CardMove(BaseModel):
    status: str


@app.post("/api/cards/{card_id}/move")
def move_card(card_id: int, data: CardMove):
    """Move um card manualmente (drag-and-drop no kanban).
    Além de mudar o status, SINCRONIZA o estado da conversa — assim o bot
    continua o atendimento a partir da nova etapa que o operador definiu."""
    status = (data.status or "").strip().lower()
    if status not in _STATUS_TO_STATE:
        raise HTTPException(status_code=400,
                            detail=f"Status inválido: {status}")
    card = Card.get_by_id(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card não encontrado")

    status_antigo = card.get("status")
    Card.update_status(card_id, status)

    # Sincroniza o estado da conversa para o bot continuar coerente
    novo_estado = _STATUS_TO_STATE[status]
    try:
        Conversation.save_message(
            phone=card["phone"],
            message=f"[Operador moveu este atendimento para: {_STATUS_LABEL[status]}]",
            role="sistema",
            state=novo_estado,
        )
    except Exception as e:
        logger.warning(f"[MOVE] Falha ao sincronizar estado da conversa: {e}")

    AuditLog.log("card_movido_manual", actor="operador", phone=card["phone"],
                 details={"card_id": card_id, "de": status_antigo, "para": status})
    logger.info(f"[MOVE] Card #{card_id} movido manualmente: {status_antigo} → {status} "
                f"| estado da conversa → {novo_estado}")
    return {"ok": True, "card_id": card_id, "status": status,
            "estado_conversa": novo_estado}


@app.get("/api/board")
def get_board():
    """Cards agrupados por status + leads de pós-vendas + conversas ativas."""
    board = {"conversando": [], "pronto": [], "ajuste": [], "aguardando_pagamento": [], "entregue": [], "fechado": [], "pos_vendas": []}
    for card in Card.get_all():
        status = card.get("status")
        if status in board:
            board[status].append(card)
    # Pós-vendas são leads separados (não cards de pedido)
    board["pos_vendas"] = PosVendas.get_all()
    # Conversas ativas (INICIANDO/BRIEFING/ORCAMENTO sem card no kanban)
    board["conversando"] = Conversation.get_conversando()
    return board


@app.get("/api/stats")
def get_stats():
    """Estatísticas completas para o dashboard."""
    board = get_board()
    fin = ClientProfile.get_financial_stats()
    return {
        "pronto":               len(board["pronto"]),
        "ajuste":               len(board["ajuste"]),
        "aguardando_pagamento": len(board["aguardando_pagamento"]),
        "entregue":             len(board["entregue"]),
        "fechado":              len(board["fechado"]),
        "total_cards":          sum(len(v) for v in board.values()),
        "total_mensagens":      Conversation.count(),
        "total_clientes":       Conversation.count_clientes(),
        **fin,
    }


@app.get("/api/export/financeiro")
def export_financeiro():
    """Exporta CSV de todos os cards fechados para controle financeiro."""
    import csv, io
    cards = [c for c in Card.get_all() if c.get("status") == "fechado"]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Cliente", "Telefone", "Valor (R$)", "Cobrado", "Prompt", "Data Fechamento"])
    for c in cards:
        writer.writerow([
            c["id"],
            c.get("cliente_nome", ""),
            c.get("phone", ""),
            c.get("valor", 0),
            "Sim" if c.get("cobrado") else "Não",
            (c.get("prompt") or "")[:100],
            c.get("updated_at", ""),
        ])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=financeiro.csv"},
    )


@app.get("/api/followup/pendentes")
def followup_pendentes(horas: int = 6):
    """Lista conversas sem resposta do cliente há mais de X horas (para follow-up manual)."""
    import sqlite3 as _sq
    conn = _sq.connect(str(BASE_DIR / "board.db"))
    conn.row_factory = _sq.Row
    c = conn.cursor()
    c.execute("""
        SELECT phone, MAX(created_at) as ultima, state
        FROM conversations
        WHERE role='agente'
        GROUP BY phone
        HAVING (julianday('now') - julianday(ultima)) * 24 > ?
          AND state NOT IN ('FECHADO', 'PRODUCAO')
    """, (horas,))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return {"pendentes": rows, "total": len(rows), "horas_limite": horas}


@app.post("/api/cards/{card_id}/upload")
async def upload_imagem(card_id: int, file: UploadFile = File(...)):
    """
    Recebe o ARQUIVO da imagem gerada (upload local — sem URL).

    Fluxo ÚNICO (pago e grátis):
      → salva imagem LIMPA (imagem_final_url = caminho limpo)
      → aplica marca d'água
      → envia imagem COM marca d'água ao cliente
      → card → 'entregue'

    O card só vai para 'aguardando_pagamento' quando o cliente
    der OK em TODOS os cards da sessão — o pipeline cuida disso.
    Após confirmação de pagamento, o operador libera a imagem limpa.
    """
    card = Card.get_by_id(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card não encontrado")

    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"Formato não suportado ({ext or 'desconhecido'}). "
                   f"Use JPG, PNG, WEBP ou GIF.",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Arquivo vazio")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="Arquivo maior que 15 MB")

    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    filename = f"card{card_id}_{stamp}{ext}"
    dest = UPLOAD_DIR / filename
    dest.write_bytes(content)
    rel_url = f"/uploads/{filename}"

    # Verifica se é a primeira imagem já enviada a este cliente
    # (nenhum outro card 'entregue' ou superior para este phone)
    import sqlite3 as _sq_up
    _conn_up = _sq_up.connect(str(BASE_DIR / "board.db"))
    _outros_entregues = _conn_up.execute(
        "SELECT COUNT(*) FROM cards WHERE phone=? AND id!=? "
        "AND status IN ('entregue','aguardando_pagamento','fechado')",
        (card["phone"], card_id)
    ).fetchone()[0]
    _conn_up.close()
    is_primeira_imagem = (_outros_entregues == 0)

    # Marca card como entregue; imagem_final_url aponta para a imagem LIMPA
    Card.upload_imagem(card_id, rel_url)

    enviado = False
    if ZAPI_CONFIGURED and zapi is not None:
        caption = "Olha como ficou! 🎨 Me diz o que achou — se quiser alguma mudança é só falar!"

        if is_primeira_imagem:
            # Primeira imagem: sempre entregue limpa (sem marca d'água)
            send_path = dest
            log_wm = "sem marca d'água (primeira imagem)"
        else:
            # Demais imagens: marca d'água até confirmação do pagamento
            send_path = dest
            try:
                wm_path = _apply_watermark(dest)
                send_path = wm_path
                log_wm = "com marca d'água"
            except Exception as e:
                logger.warning(f"[BOARD] Falha na marca d'água: {e} — enviando imagem sem marca")
                log_wm = "sem marca d'água (fallback)"

        try:
            enviado = await zapi.send_image_file(card["phone"], str(send_path), caption)
        except Exception as e:
            logger.error(f"[BOARD] Falha ao enviar imagem para {card['phone']}: {e}")
        Conversation.save_message(
            phone=card["phone"],
            message=f"[imagem enviada ao cliente {log_wm} para aprovação]",
            role="agente",
            state="ENTREGA",
        )

    logger.info(f"[BOARD] Card #{card_id} → entregue ({filename}) | {log_wm} | WhatsApp: {enviado}")
    return {
        "status": "entregue",
        "card_id": card_id,
        "imagem_url": rel_url,
        "enviado_whatsapp": enviado,
    }


_UPSELL_PITCH_APP = (
    "Antes de ir, posso te contar uma coisa?\n\n"
    "Todo esse atendimento — do primeiro *oi* até a entrega da sua imagem — "
    "foi feito 100% por *agentes de Inteligência Artificial* 🤖 "
    "Nenhuma pessoa digitou nada do outro lado.\n\n"
    "Se você quiser ter um sistema assim respondendo os clientes do seu negócio, "
    "fechando pedidos e entregando automaticamente, posso te conectar com nosso time. "
    "Tem interesse? 🚀"
)


@app.post("/api/cards/{card_id}/confirmar_pagamento")
async def confirmar_pagamento(card_id: int):
    """
    Operador confirma pagamento (ou libera entrega para pedido grátis).

    Fluxo:
      → envia imagem LIMPA (sem marca d'água) ao cliente
      → card → 'fechado' + cobrado=1 (se valor > 0)
      → se TODOS os cards da sessão confirmados:
          bot envia pitch B2B de IA + conversa → FECHADO
    """
    card = Card.get_by_id(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card não encontrado")
    if card.get("status") != "aguardando_pagamento":
        raise HTTPException(status_code=400, detail="Card não está aguardando pagamento")

    clean_url = card.get("imagem_final_url")
    if not clean_url:
        raise HTTPException(status_code=400, detail="URL da imagem limpa não encontrada no card")

    clean_path = BASE_DIR / clean_url.lstrip("/")
    if not clean_path.exists():
        raise HTTPException(status_code=404, detail=f"Arquivo não encontrado: {clean_path.name}")

    phone = card["phone"]
    is_paid = (card.get("valor") or 0) > 0

    # Fecha o card e marca como cobrado (se pago)
    import sqlite3 as _sq3
    _db_p = str(BASE_DIR / "board.db")
    _c2 = _sq3.connect(_db_p)
    if is_paid:
        _c2.execute(
            "UPDATE cards SET status='fechado', cobrado=1, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (card_id,)
        )
    else:
        _c2.execute(
            "UPDATE cards SET status='fechado', updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (card_id,)
        )
    _c2.commit()

    # Verifica se ainda há cards aguardando pagamento para este cliente
    _remaining = _c2.execute(
        "SELECT COUNT(*) FROM cards WHERE phone=? AND status='aguardando_pagamento'",
        (phone,)
    ).fetchone()[0]
    _c2.close()

    # Envia imagem limpa ao cliente
    # Estado da conversa: FECHADO se é o último card, AGUARDANDO_PAGAMENTO se há mais
    _conv_state_entrega = "FECHADO" if _remaining == 0 else "AGUARDANDO_PAGAMENTO"
    enviado = False
    if ZAPI_CONFIGURED and zapi is not None:
        caption = "Aqui está sua imagem final, sem marca d'água! 🎨✨"
        try:
            enviado = await zapi.send_image_file(phone, str(clean_path), caption)
        except Exception as e:
            logger.error(f"[BOARD] Falha ao enviar imagem final para {phone}: {e}")
        Conversation.save_message(
            phone=phone,
            message="[imagem final sem marca d'água enviada ao cliente]",
            role="agente",
            state=_conv_state_entrega,
        )

    # Se não há mais cards pendentes → envia pitch B2B (conversa já está em FECHADO)
    if _remaining == 0 and ZAPI_CONFIGURED and zapi is not None:
        try:
            await zapi.send_text(phone, _UPSELL_PITCH_APP)
            Conversation.save_message(
                phone=phone,
                message=_UPSELL_PITCH_APP,
                role="agente",
                state="FECHADO",
            )
            logger.info(f"[BOARD] Upsell B2B enviado para {phone} — todos os cards finalizados")
        except Exception as e:
            logger.warning(f"[BOARD] Falha ao enviar upsell para {phone}: {e}")

    AuditLog.log("pagamento_confirmado", actor="operador", phone=phone,
                 details={"card_id": card_id, "valor": card.get("valor", 0),
                          "restantes": _remaining})
    logger.info(f"[BOARD] Card #{card_id} → fechado | restantes={_remaining} | WhatsApp: {enviado}")
    return {
        "status": "fechado",
        "card_id": card_id,
        "imagem_final_url": clean_url,
        "enviado_whatsapp": enviado,
        "upsell_enviado": _remaining == 0,
    }


@app.post("/api/cards/{card_id}/ajuste")
def request_ajuste(card_id: int, data: CardAjuste):
    """Cliente pediu ajuste — registra feedback e novo prompt; volta para 'ajuste'."""
    if not Card.request_adjustment(card_id, data.feedback, data.novo_prompt):
        raise HTTPException(status_code=404, detail="Card não encontrado")
    return {"status": "ajuste", "novo_prompt": data.novo_prompt}


# ── Conversas ──────────────────────────────────────────────────────────────
@app.get("/api/conversations/recent")
def conversations_recent(limit: int = 30):
    """Mensagens recentes de todos os clientes — alimenta o feed do monitor."""
    return Conversation.get_recent(limit)


@app.get("/api/conversations/{phone}")
def conversations_by_phone(phone: str, limit: int = 50):
    """Histórico completo de um cliente."""
    return Conversation.get_history(phone, limit)


# ── Controle do Bot (pausa / retomada / envio manual) ──────────────────────

@app.get("/api/bot/paused")
def get_paused_phones():
    """Lista todos os telefones com bot pausado."""
    return BotControl.get_paused()


@app.post("/api/bot/pause/{phone}")
def pause_bot(phone: str):
    """Pausa o bot para um número — o operador assume o controle."""
    BotControl.pause(phone)
    AuditLog.log("bot_paused", actor="operador", phone=phone)
    logger.info(f"[BOT CONTROL] Bot PAUSADO para {phone}")
    return {"status": "paused", "phone": phone}


@app.post("/api/bot/resume/{phone}")
def resume_bot(phone: str):
    """Retoma o bot para um número."""
    BotControl.resume(phone)
    AuditLog.log("bot_resumed", actor="operador", phone=phone)
    logger.info(f"[BOT CONTROL] Bot RETOMADO para {phone}")
    return {"status": "active", "phone": phone}


@app.post("/api/bot/send")
async def send_manual_message(data: ManualMessage):
    """
    Operador envia mensagem manual via Z-API.
    Salva no histórico com role='agente' para aparecer no feed.
    """
    phone = "".join(c for c in data.phone if c.isdigit())
    if not phone:
        raise HTTPException(status_code=400, detail="Telefone inválido")

    enviado = False
    if ZAPI_CONFIGURED and zapi is not None:
        try:
            enviado = await zapi.send_text(phone, data.text)
        except Exception as e:
            logger.error(f"[BOT CONTROL] Falha ao enviar manual para {phone}: {e}")
    else:
        logger.warning("[BOT CONTROL] Z-API não configurado — mensagem não enviada")

    # Salva no histórico para aparecer no feed do dashboard
    Conversation.save_message(
        phone=phone,
        message=data.text,
        role="operador",
        state=Conversation.get_current_state(phone),
    )
    AuditLog.log("manual_message_sent", actor="operador", phone=phone,
                 details={"text": data.text[:120], "enviado": enviado})
    logger.info(f"[BOT CONTROL] Mensagem manual para {phone} | enviado: {enviado}")
    return {"status": "ok", "enviado_whatsapp": enviado}


# ── Prospecção Ativa ───────────────────────────────────────────────────────

# Mensagens de disparo (personalizadas com nome e negócio)
_MSG_INICIAL = (
    "Oi {nome}! 👋 Tudo bem?\n\n"
    "Vi que você tem {negocio} e queria te apresentar a *ImagenAI* — "
    "fazemos fotos profissionais de produtos com IA, com qualidade de estúdio, "
    "sem precisar de fotógrafo.\n\n"
    "🎁 O *primeiro pedido é por nossa conta*, sem custo nenhum!\n\n"
    "Quer ver como funciona?"
)

# Versão genérica — usada quando não temos nome/negócio do prospecto
_MSG_INICIAL_GENERICA = (
    "Oi! 👋 Tudo bem?\n\n"
    "Queria te apresentar a *ImagenAI* — fazemos fotos profissionais de produtos com IA, "
    "com qualidade de estúdio, sem precisar de fotógrafo.\n\n"
    "🎁 O *primeiro pedido é por nossa conta*, sem custo nenhum!\n\n"
    "Você tem algum produto ou serviço que precisa de fotos?"
)

_MSG_FOLLOWUP = (
    "Oi {nome}! 😊 Passando pra lembrar da ImagenAI — "
    "fazemos fotos profissionais de produtos com IA e o *primeiro pedido é gratuito*. "
    "Se quiser experimentar é só responder aqui! 📸"
)

_MSG_FOLLOWUP_GENERICO = (
    "Oi! 😊 Passando pra lembrar da ImagenAI — "
    "fazemos fotos profissionais de produtos com IA e o *primeiro pedido é gratuito*. "
    "Se quiser experimentar é só responder aqui! 📸"
)

# ── Abordagem Antes/Depois ─────────────────────────────────────────────────
_MSG_ANTES_DEPOIS = (
    "Oi {nome}! 👋\n\n"
    "Vi o {negocio} de vocês e fiz uma amostra rápida — peguei uma foto do perfil de vocês "
    "e transformei com a nossa IA.\n\n"
    "📸 *Antes → Depois* (tá na imagem)\n\n"
    "Esse já é o presente de boas-vindas, sem custo nenhum.\n\n"
    "O que acha? Quer que a gente faça mais assim pra vocês?"
)

_MSG_ANTES_DEPOIS_GENERICA = (
    "Oi! 👋\n\n"
    "Fiz uma amostra rápida — peguei uma foto e transformei com a nossa IA.\n\n"
    "📸 *Antes → Depois* (tá na imagem)\n\n"
    "Esse já é o presente de boas-vindas, sem custo nenhum.\n\n"
    "O que acha? Quer que a gente faça mais assim pra você?"
)

PROSPECT_IMGS_DIR = BASE_DIR / "prospect_imgs"
PROSPECT_IMGS_DIR.mkdir(exist_ok=True)




@app.get("/api/prospects")
def list_prospects(lote: str = None):
    return Prospect.get_all(lote=lote)


@app.get("/api/prospects/lotes")
def list_lotes():
    return Prospect.get_lotes()


@app.post("/api/prospects")
def create_prospect(data: ProspectCreate):
    phone_clean = "".join(c for c in data.phone if c.isdigit())
    if len(phone_clean) < 10:
        raise HTTPException(status_code=400, detail="Telefone inválido")
    try:
        return Prospect.create(phone_clean, data.nome, data.negocio, data.notas or "", data.lote or "")
    except Exception as e:
        raise HTTPException(status_code=409, detail=f"Prospecto já existe: {e}")


@app.get("/api/prospects/scrape/nichos")
def scrape_nichos():
    """Retorna nichos disponíveis para o scraper."""
    try:
        import sys
        from pathlib import Path as _P
        sys.path.insert(0, str(_P(__file__).resolve().parent.parent))
        from prospect_scraper import NICHO_TAGS
        return {"nichos": list(NICHO_TAGS.keys())}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Scraper não disponível: {e}")


@app.post("/api/prospects/scrape")
async def scrape_and_insert(req: ScrapeRequest):
    """
    Busca prospects no OpenStreetMap e insere direto no board como lote.
    Retorna estatísticas + nome do lote criado.
    """
    cidade = (req.cidade or "").strip()
    nicho  = (req.nicho or "").strip().lower()
    if not cidade or not nicho:
        raise HTTPException(status_code=400, detail="Cidade e nicho são obrigatórios")
    if req.max < 1 or req.max > 500:
        raise HTTPException(status_code=400, detail="max deve estar entre 1 e 500")

    # Lote padrão se não especificado
    import re as _re, unicodedata as _ud
    def _slug(s):
        s = _ud.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
        return _re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()
    lote = (req.lote or "").strip() or f"{nicho}_{_slug(cidade)}"

    # Importa scraper
    try:
        import sys
        from pathlib import Path as _P
        sys.path.insert(0, str(_P(__file__).resolve().parent.parent))
        from prospect_scraper import scrape_prospects
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Scraper indisponível: {e}")

    logger.info(f"[SCRAPE] Iniciando: cidade='{cidade}' nicho='{nicho}' lote='{lote}' max={req.max}")
    result = await scrape_prospects(
        cidade=cidade, nicho=nicho,
        max_results=req.max, keep_chains=req.keep_chains,
        dedup_against_db=True,
    )

    if not result["ok"]:
        raise HTTPException(status_code=502, detail=f"Erro no scraper: {result.get('error')}")

    # Insere prospects no banco
    inseridos = 0
    duplicados = 0
    erros = 0
    for r in result["results"]:
        notas = r.get("endereco") or ""
        if r.get("website"):
            notas = (notas + " | " + r["website"]).strip(" |")
        try:
            Prospect.create(
                phone=r["phone"], nome=r["nome"][:60],
                negocio=r["negocio"][:60], notas=notas[:300], lote=lote,
            )
            inseridos += 1
        except Exception as e:
            # Geralmente "UNIQUE constraint failed" — já existe
            msg = str(e).lower()
            if "unique" in msg or "duplicate" in msg:
                duplicados += 1
            else:
                erros += 1
                logger.warning(f"[SCRAPE] Erro ao inserir {r.get('phone')}: {e}")

    logger.info(f"[SCRAPE] Concluído: {inseridos} inseridos, {duplicados} dup, {erros} erros")
    AuditLog.log("prospects_scraped", actor="operador", phone="",
                 details={"cidade": cidade, "nicho": nicho, "lote": lote,
                          "inseridos": inseridos, "raw": result["raw_count"]})

    return {
        "status": "ok",
        "lote":                lote,
        "encontrados":         result["raw_count"],
        "inseridos":           inseridos,
        "duplicados":          duplicados,
        "filtrados_existentes": result["filtered_existing"],
        "erros":               erros,
        "exhausted":           result.get("exhausted", False),
        "solicitado":          req.max,
    }


@app.delete("/api/prospects/{pid}")
def delete_prospect(pid: int):
    p = Prospect.get_by_id(pid)
    if not p or not Prospect.delete(pid):
        raise HTTPException(status_code=404, detail="Prospecto não encontrado")
    AuditLog.log("prospect_deleted", actor="operador", phone=p.get("phone"),
                 details={"nome": p.get("nome"), "negocio": p.get("negocio")})
    return {"deleted": pid}


@app.post("/api/prospects/{pid}/upload_antes_depois")
async def upload_antes_depois(
    pid: int,
    antes: UploadFile = File(...),
    depois: UploadFile = File(...),
):
    """Faz upload das imagens antes e depois (separadas)."""
    prospect = Prospect.get_by_id(pid)
    if not prospect:
        raise HTTPException(status_code=404, detail="Prospecto não encontrado")

    ext_a  = Path(antes.filename).suffix.lower() or ".jpg"
    ext_d  = Path(depois.filename).suffix.lower() or ".jpg"
    path_a = PROSPECT_IMGS_DIR / f"{pid}_antes{ext_a}"
    path_d = PROSPECT_IMGS_DIR / f"{pid}_depois{ext_d}"

    path_a.write_bytes(await antes.read())
    path_d.write_bytes(await depois.read())

    Prospect.set_antes_depois(pid, str(path_a), str(path_d))
    AuditLog.log("prospect_antes_depois_upload", actor="operador", phone=prospect.get("phone"),
                 details={"pid": pid})
    logger.info(f"[ANTES/DEPOIS] Imagens salvas para prospecto #{pid}")
    return {"status": "ok"}


@app.get("/api/prospects/{pid}/img_antes")
def get_img_antes(pid: int):
    p = Prospect.get_by_id(pid)
    if not p or not p.get("img_antes"):
        raise HTTPException(status_code=404)
    return FileResponse(p["img_antes"])


@app.get("/api/prospects/{pid}/img_depois")
def get_img_depois(pid: int):
    p = Prospect.get_by_id(pid)
    if not p or not p.get("img_depois"):
        raise HTTPException(status_code=404)
    return FileResponse(p["img_depois"])


@app.post("/api/prospects/{pid}/disparar")
async def disparar_prospect(pid: int):
    """Envia mensagem inicial ao prospecto via Z-API."""
    prospect = Prospect.get_by_id(pid)
    if not prospect:
        raise HTTPException(status_code=404, detail="Prospecto não encontrado")

    phone     = prospect.get("phone")
    nome      = (prospect.get("nome") or "").strip()
    negocio   = (prospect.get("negocio") or "").strip()
    abordagem = (prospect.get("abordagem") or "padrao").strip()

    enviado = False

    # ── Abordagem Antes/Depois ────────────────────────────────────────────
    if abordagem == "antes_depois":
        path_a = prospect.get("img_antes") or ""
        path_d = prospect.get("img_depois") or ""
        if not path_a or not path_d:
            raise HTTPException(status_code=400, detail="Imagens antes/depois não enviadas ainda")

        if nome and negocio:
            msg = _MSG_ANTES_DEPOIS.format(nome=nome, negocio=negocio)
        elif nome:
            msg = _MSG_ANTES_DEPOIS.format(nome=nome, negocio="vocês")
        else:
            msg = _MSG_ANTES_DEPOIS_GENERICA

        if ZAPI_CONFIGURED and zapi is not None:
            try:
                # 1. Texto primeiro
                await zapi.send_text(phone, msg)
                await asyncio.sleep(1)
                # 2. Foto "Antes"
                await zapi.send_image_file(phone, path_a, caption="📷 Antes")
                await asyncio.sleep(1)
                # 3. Foto "Depois"
                enviado = await zapi.send_image_file(phone, path_d, caption="✨ Depois — com a ImagenAI")
            except Exception as e:
                logger.error(f"[PROSPECT] Falha ao enviar antes/depois para {phone}: {e}")
        else:
            logger.warning("[PROSPECT] Z-API não configurado — salvando só no histórico")

    # ── Abordagem Padrão ─────────────────────────────────────────────────
    else:
        if nome and negocio:
            msg = _MSG_INICIAL.format(nome=nome, negocio=negocio)
        elif nome:
            msg = _MSG_INICIAL.format(nome=nome, negocio="seu negócio")
        else:
            msg = _MSG_INICIAL_GENERICA

        # Verifica se o lote tem imagens (antes/depois) configuradas
        _lote_tag   = (prospect.get("lote") or "").strip()
        _lote_cfg   = LoteConfig.get(_lote_tag) if _lote_tag else {"img_path": "", "img_path_2": ""}
        _lote_img   = _lote_cfg.get("img_path",   "")
        _lote_img2  = _lote_cfg.get("img_path_2", "")
        _lote_msg   = (_lote_cfg.get("mensagem") or "").strip()
        # Mensagem customizada do lote sobrescreve a padrão (se definida)
        if _lote_msg:
            msg = _lote_msg.replace("{nome}", nome or "").replace("{negocio}", negocio or "seu negócio").strip()

        _has_antes  = bool(_lote_img  and Path(_lote_img).exists())
        _has_depois = bool(_lote_img2 and Path(_lote_img2).exists())

        if ZAPI_CONFIGURED and zapi is not None:
            try:
                if _has_antes and _has_depois:
                    # Sequência: antes (sem caption) → depois (com caption/msg)
                    await zapi.send_image_file(phone, _lote_img,  caption="📷 Antes")
                    await asyncio.sleep(1)
                    enviado = await zapi.send_image_file(phone, _lote_img2, caption=f"✨ Depois\n\n{msg}".strip())
                    logger.info(f"[PROSPECT] Enviado antes+depois para {phone}")
                elif _has_antes:
                    enviado = await zapi.send_image_file(phone, _lote_img, caption=msg)
                    logger.info(f"[PROSPECT] Enviado com imagem de lote para {phone}")
                else:
                    enviado = await zapi.send_text(phone, msg)
            except Exception as e:
                logger.error(f"[PROSPECT] Falha ao enviar para {phone}: {e}")
        else:
            logger.warning("[PROSPECT] Z-API não configurado — salvando só no histórico")

    # Salva no histórico
    Conversation.save_message(phone=phone, message=msg, role="agente", state="INICIANDO")
    Prospect.mark_sent(pid)
    AuditLog.log("prospect_disparado", actor="operador", phone=phone,
                 details={"pid": pid, "nome": nome, "abordagem": abordagem, "enviado": enviado})
    logger.info(f"[PROSPECT] Disparo #{pid} ({phone}) | abordagem={abordagem} | enviado: {enviado}")
    return {"status": "enviado", "phone": phone, "enviado_whatsapp": enviado, "msg": msg, "abordagem": abordagem}


@app.post("/api/prospects/disparar_pendentes")
async def disparar_pendentes(lote: str = ""):
    """Dispara mensagem inicial para todos os prospectos pendentes (do lote, se informado)."""
    lote = (lote or "").strip()
    todos = Prospect.get_all(lote=lote if lote else None)
    pendentes = [p for p in todos if p.get("status") == "pendente"]
    resultados = []
    for p in pendentes:
        try:
            r = await disparar_prospect(p["id"])
            resultados.append({"id": p["id"], "phone": p["phone"], "ok": True, **r})
        except Exception as e:
            resultados.append({"id": p["id"], "phone": p["phone"], "ok": False, "erro": str(e)})
    return {"disparados": len(resultados), "resultados": resultados}


# ── Import CSV ─────────────────────────────────────────────────────────────────
@app.post("/api/prospects/import_csv")
async def import_csv(file: UploadFile = File(...), lote: str = ""):
    """Importa prospectos de um arquivo CSV (colunas: nome, whatsapp, categoria)."""
    content = await file.read()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")

    lote = (lote or "").strip()
    reader = csv.DictReader(io.StringIO(text))
    imported = 0
    skipped  = 0
    errors   = []

    for row in reader:
        nome    = (row.get("nome") or "").strip()
        raw_ph  = row.get("whatsapp") or row.get("telefone") or row.get("phone") or ""
        phone   = "".join(c for c in raw_ph if c.isdigit())
        negocio = (row.get("categoria") or row.get("negocio") or "").strip()

        if not phone or len(phone) < 10:
            errors.append(f"Telefone inválido: {dict(row)}")
            skipped += 1
            continue
        try:
            Prospect.create(phone, nome, negocio, "", lote)
            imported += 1
            AuditLog.log("prospect_csv_import", actor="operador", phone=phone,
                         details={"nome": nome, "negocio": negocio, "lote": lote})
        except Exception:
            skipped += 1  # duplicado ou erro de constraint

    logger.info(f"[CSV] Lote='{lote}' | Importados: {imported} | Pulados: {skipped}")
    return {"imported": imported, "skipped": skipped, "lote": lote, "errors": errors}


# ── Disparo em lote com delay randômico ───────────────────────────────────────
_lote_running = False
_lote_stop_requested = False
_lote_status: dict = {
    "total": 0, "sent": 0, "current": "", "done": True,
    "waiting_secs": 0, "errors": []
}


async def _run_lote(pendentes: list):
    global _lote_running, _lote_stop_requested, _lote_status
    try:
        for i, p in enumerate(pendentes):
            if _lote_stop_requested:
                logger.info("[LOTE] Parada solicitada — interrompendo.")
                break

            nome_cur = (p.get("nome") or p.get("phone") or "")
            _lote_status["current"] = nome_cur
            _lote_status["waiting_secs"] = 0
            try:
                await disparar_prospect(p["id"])
                _lote_status["sent"] += 1
                logger.info(f"[LOTE] Enviado {_lote_status['sent']}/{_lote_status['total']} → {nome_cur}")
            except Exception as e:
                _lote_status["errors"].append(str(e))
                logger.warning(f"[LOTE] Erro ao enviar para {nome_cur}: {e}")

            if i < len(pendentes) - 1 and not _lote_stop_requested:
                delay = random.randint(60, 120)   # 1 a 2 minutos
                _lote_status["waiting_secs"] = delay
                logger.info(f"[LOTE] Aguardando {delay}s antes do próximo…")
                # Espera em fatias de 1s para reagir rápido ao stop
                for _ in range(delay):
                    if _lote_stop_requested:
                        break
                    await asyncio.sleep(1)
    finally:
        _lote_running         = False
        _lote_stop_requested  = False
        _lote_status["done"]    = True
        _lote_status["current"] = ""
        _lote_status["waiting_secs"] = 0
        logger.info("[LOTE] Disparo em lote encerrado.")


@app.post("/api/prospects/disparar_lote")
async def disparar_lote(background_tasks: BackgroundTasks, lote: str = ""):
    """Inicia disparo em lote com delay randômico de 1-5 min entre mensagens."""
    global _lote_running, _lote_status
    if _lote_running:
        raise HTTPException(status_code=409, detail="Lote já em execução")

    lote = (lote or "").strip()
    todos = Prospect.get_all(lote=lote if lote else None)
    pendentes = [p for p in todos if p.get("status") == "pendente"]
    if not pendentes:
        return {"status": "nenhum_pendente", "total": 0}

    _lote_running = True
    _lote_status  = {
        "total": len(pendentes), "sent": 0,
        "lote": lote,
        "current": pendentes[0].get("nome") or pendentes[0].get("phone"),
        "done": False, "waiting_secs": 0, "errors": []
    }
    background_tasks.add_task(_run_lote, pendentes)
    logger.info(f"[LOTE] Iniciando lote='{lote}' com {len(pendentes)} prospectos")
    return {"status": "iniciado", "total": len(pendentes), "lote": lote}


@app.get("/api/prospects/lote_status")
def get_lote_status():
    return {"running": _lote_running, **_lote_status}


@app.post("/api/prospects/lote_parar")
def parar_lote():
    """Para o lote em execução após o envio atual terminar."""
    global _lote_stop_requested
    if not _lote_running:
        return {"status": "nenhum_lote_rodando"}
    _lote_stop_requested = True
    return {"status": "parada_solicitada"}


@app.get("/api/prospects/lote_preview/{lote}")
def get_lote_preview(lote: str):
    """
    Retorna prévia de como o disparo vai ser enviado:
    - mensagem renderizada com nome/negócio do primeiro prospecto
    - URL da imagem (se configurada)
    - lista dos primeiros 5 destinatários pendentes
    - total de pendentes no lote
    """
    todos     = Prospect.get_all(lote=lote if lote and lote != "__all__" else None)
    pendentes = [p for p in todos if p.get("status") == "pendente"]

    cfg      = LoteConfig.get(lote) if lote and lote != "__all__" else {"img_path": "", "mensagem": ""}
    img_path = cfg.get("img_path", "")
    msg_tpl  = (cfg.get("mensagem") or "").strip()

    # Converte path absoluto → URL relativa /uploads/...
    img_url = ""
    if img_path and Path(img_path).exists():
        img_url = f"/uploads/{Path(img_path).name}"

    # Renderiza a mensagem usando o primeiro prospecto como exemplo
    samples = []
    for p in pendentes[:5]:
        nome    = (p.get("nome") or "").strip()
        negocio = (p.get("negocio") or "").strip()
        tpl = msg_tpl or (_MSG_INICIAL if (nome and negocio) else _MSG_INICIAL_GENERICA)
        msg_rendered = (
            tpl
            .replace("{nome}", nome or "você")
            .replace("{negocio}", negocio or "seu negócio")
        )
        samples.append({
            "phone":   p.get("phone"),
            "nome":    nome or "—",
            "negocio": negocio or "—",
            "msg":     msg_rendered,
        })

    # Mensagem de exemplo para o preview (usa o primeiro ou genérica)
    if samples:
        preview_msg = samples[0]["msg"]
    else:
        tpl = msg_tpl or _MSG_INICIAL_GENERICA
        preview_msg = tpl.replace("{nome}", "João").replace("{negocio}", "sua loja")

    return {
        "lote":          lote,
        "total_pendente": len(pendentes),
        "has_image":     bool(img_url),
        "img_url":       img_url,
        "preview_msg":   preview_msg,
        "samples":       samples,
    }


@app.post("/api/prospects/lote_imagem/{lote}")
async def upload_lote_imagem(lote: str, file: UploadFile = File(...), slot: int = 1):
    """Faz upload da imagem 'antes' (slot=1) ou 'depois' (slot=2) do lote."""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXT:
        raise HTTPException(status_code=400, detail=f"Formato não suportado ({ext})")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Arquivo vazio")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="Arquivo maior que 15 MB")
    stamp    = datetime.now().strftime("%Y%m%d%H%M%S")
    slot_tag = "antes" if slot == 1 else "depois"
    filename = f"lote_{lote}_{slot_tag}_{stamp}{ext}"
    dest     = UPLOAD_DIR / filename
    dest.write_bytes(content)
    if slot == 1:
        LoteConfig.set(lote, img_path=str(dest))
    else:
        LoteConfig.set(lote, img_path_2=str(dest))
    logger.info(f"[LOTE IMG] Slot {slot_tag} salvo para lote='{lote}': {filename}")
    return {"lote": lote, "slot": slot_tag, "filename": filename}


@app.delete("/api/prospects/lote_imagem/{lote}")
def delete_lote_imagem(lote: str, slot: int = 1):
    """Remove a imagem antes (slot=1) ou depois (slot=2) do lote."""
    LoteConfig.clear_image(lote, slot=slot)
    return {"lote": lote, "slot": slot, "cleared": True}


@app.get("/api/prospects/lote_config/{lote}")
def get_lote_config(lote: str):
    """Retorna configuração do lote (imagens antes/depois + mensagem)."""
    cfg = LoteConfig.get(lote)

    def _enrich(key: str, out_prefix: str):
        p_str = cfg.get(key, "")
        if p_str and Path(p_str).exists():
            p = Path(p_str)
            cfg[f"{out_prefix}_filename"] = p.name
            cfg[f"{out_prefix}_url"]      = f"/uploads/{p.name}"
            cfg[f"has_{out_prefix}"]      = True
        else:
            cfg[f"{out_prefix}_filename"] = ""
            cfg[f"{out_prefix}_url"]      = ""
            cfg[f"has_{out_prefix}"]      = False

    _enrich("img_path",   "img")
    _enrich("img_path_2", "img2")
    # Retrocompatibilidade
    cfg["has_image"]    = cfg["has_img"]
    cfg["img_url"]      = cfg["img_url"]
    cfg["img_filename"] = cfg["img_filename"]
    return cfg


@app.post("/api/prospects/lote_config/{lote}")
async def save_lote_config(lote: str, body: LoteConfigUpdate):
    """Salva a mensagem personalizada do lote."""
    mensagem = (body.mensagem or "").strip()
    LoteConfig.set(lote, mensagem=mensagem)
    return {"lote": lote, "mensagem": mensagem}


@app.post("/api/prospects/followup")
async def enviar_followups():
    """Envia follow-up (2a tentativa) a prospectos sem resposta há 24h."""
    pendentes = Prospect.get_pending_followup(horas=24)
    resultados = []
    for p in pendentes:
        nome    = (p.get("nome") or "").strip()
        negocio = (p.get("negocio") or "").strip()
        phone   = p.get("phone")
        if nome:
            msg = _MSG_FOLLOWUP.format(nome=nome, negocio=negocio or "seu negócio")
        else:
            msg = _MSG_FOLLOWUP_GENERICO

        enviado = False
        if ZAPI_CONFIGURED and zapi is not None:
            try:
                enviado = await zapi.send_text(phone, msg)
            except Exception as e:
                logger.error(f"[FOLLOWUP] Falha {phone}: {e}")

        Conversation.save_message(
            phone=phone, message=msg, role="agente", state="INICIANDO"
        )
        Prospect.mark_sent(p["id"])
        resultados.append({"id": p["id"], "phone": phone, "enviado": enviado})

    logger.info(f"[FOLLOWUP] {len(resultados)} follow-ups enviados")
    return {"followups": len(resultados), "resultados": resultados}


# ── Portfólio ─────────────────────────────────────────────────────────────

class PortfolioCreate(BaseModel):
    image_url: str
    categoria: Optional[str] = "geral"
    descricao: Optional[str] = ""


@app.get("/api/portfolio")
def list_portfolio(ativo_only: bool = False):
    return Portfolio.get_all(ativo_only=ativo_only)


@app.post("/api/portfolio")
def add_portfolio(data: PortfolioCreate):
    item = Portfolio.add(data.image_url, data.categoria or "geral", data.descricao or "")
    AuditLog.log("portfolio_adicionado", actor="operador",
                 details={"image_url": data.image_url, "categoria": data.categoria})
    return item


@app.post("/api/portfolio/{pid}/toggle")
def toggle_portfolio(pid: int):
    items = Portfolio.get_all()
    item = next((i for i in items if i["id"] == pid), None)
    if not item:
        raise HTTPException(status_code=404, detail="Item não encontrado")
    new_ativo = not bool(item["ativo"])
    Portfolio.set_ativo(pid, new_ativo)
    AuditLog.log("portfolio_toggle", actor="operador",
                 details={"pid": pid, "ativo": new_ativo})
    return {"id": pid, "ativo": new_ativo}


@app.delete("/api/portfolio/{pid}")
def delete_portfolio(pid: int):
    if not Portfolio.delete(pid):
        raise HTTPException(status_code=404, detail="Item não encontrado")
    AuditLog.log("portfolio_removido", actor="operador", details={"pid": pid})
    return {"deleted": pid}


@app.post("/api/cards/{card_id}/upload_portfolio")
async def upload_to_portfolio(card_id: int, file: UploadFile = File(...),
                               categoria: str = "geral", descricao: str = ""):
    """Faz upload de imagem e já adiciona ao portfólio."""
    card = Card.get_by_id(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card não encontrado")

    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXT:
        raise HTTPException(status_code=400, detail=f"Formato não suportado ({ext})")

    content = await file.read()
    if not content or len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="Arquivo inválido ou muito grande")

    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    filename = f"portfolio_{stamp}{ext}"
    dest = UPLOAD_DIR / filename
    dest.write_bytes(content)
    url = f"/uploads/{filename}"

    item = Portfolio.add(url, categoria, descricao)
    AuditLog.log("portfolio_upload", actor="operador",
                 details={"card_id": card_id, "url": url, "categoria": categoria})
    return {"status": "ok", "item": item}


# ── Configuração de Preços ─────────────────────────────────────────────────

class PricingUpdate(BaseModel):
    base_price: Optional[str] = None
    min_price: Optional[str] = None
    bulk_threshold: Optional[str] = None
    bulk_discount_pct: Optional[str] = None
    video_base_price: Optional[str] = None
    pix_key: Optional[str] = None


@app.get("/api/pricing")
def get_pricing():
    return PricingConfig.get_all()


@app.post("/api/pricing")
def update_pricing(data: PricingUpdate):
    updates = {k: v for k, v in data.dict().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="Nenhum campo para atualizar")
    PricingConfig.set_many(updates)
    AuditLog.log("pricing_updated", actor="operador", details=updates)
    return {"status": "ok", "updated": updates}


# ── LGPD / Opt-out ─────────────────────────────────────────────────────────

@app.get("/api/optout")
def list_optouts():
    return Optout.get_all()


@app.delete("/api/optout/{phone}")
def remove_optout(phone: str):
    phone_clean = "".join(c for c in phone if c.isdigit())
    if not Optout.remove(phone_clean):
        raise HTTPException(status_code=404, detail="Número não encontrado na lista de opt-out")
    AuditLog.log("optout_removed", actor="operador", phone=phone_clean)
    return {"removed": phone_clean}


@app.post("/api/optout/{phone}")
def add_optout(phone: str, reason: str = "manual"):
    phone_clean = "".join(c for c in phone if c.isdigit())
    Optout.register(phone_clean, reason)
    AuditLog.log("optout_added", actor="operador", phone=phone_clean, details={"reason": reason})
    return {"status": "ok", "phone": phone_clean}


# ── Log de Auditoria ────────────────────────────────────────────────────────

@app.get("/api/audit")
def get_audit(limit: int = 100, action: str = None, phone: str = None):
    return AuditLog.get_recent(limit=limit, action_filter=action, phone_filter=phone)


# ── Relatórios Financeiros ─────────────────────────────────────────────────

@app.get("/api/reports/revenue")
def report_revenue(days: int = 30):
    """Receita agrupada por dia nos últimos N dias."""
    return {"days": days, "data": card_get_revenue_by_period(days)}


@app.get("/api/reports/funnel")
def report_funnel():
    """Funil de conversão."""
    return card_get_funnel()


@app.get("/api/reports/delivery")
def report_delivery():
    """Tempo médio de entrega em horas."""
    return {"avg_delivery_hours": card_get_avg_delivery_hours()}


@app.get("/api/reports/by_category")
def report_by_category():
    """Receita por categoria de pedido."""
    return {"data": card_get_revenue_by_category()}


@app.get("/api/reports/summary")
def report_summary():
    """Resumo consolidado de todos os relatórios."""
    fin = ClientProfile.get_financial_stats()
    return {
        **fin,
        "avg_delivery_hours": card_get_avg_delivery_hours(),
        "revenue_30d": card_get_revenue_by_period(30),
        "funnel": card_get_funnel(),
        "by_category": card_get_revenue_by_category(),
    }


# ── Pós-Vendas (leads B2B) ─────────────────────────────────────────────────

class PosVendasStatusUpdate(BaseModel):
    status: str


@app.get("/api/pos_vendas")
def list_pos_vendas():
    return PosVendas.get_all()


@app.post("/api/pos_vendas/{phone}/status")
def update_pos_vendas_status(phone: str, data: PosVendasStatusUpdate):
    phone_clean = "".join(c for c in phone if c.isdigit())
    if data.status not in PosVendas.STATUSES:
        raise HTTPException(status_code=400, detail=f"Status inválido. Válidos: {PosVendas.STATUSES}")
    if not PosVendas.set_status(phone_clean, data.status):
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    AuditLog.log("pos_vendas_status", actor="operador", phone=phone_clean,
                 details={"status": data.status})
    return {"status": data.status, "phone": phone_clean}


@app.delete("/api/pos_vendas/{phone}")
def delete_pos_vendas(phone: str):
    phone_clean = "".join(c for c in phone if c.isdigit())
    if not PosVendas.delete(phone_clean):
        raise HTTPException(status_code=404, detail="Lead não encontrado")
    AuditLog.log("pos_vendas_deleted", actor="operador", phone=phone_clean)
    return {"deleted": phone_clean}


# ── Teste A/B ─────────────────────────────────────────────────────────────
@app.get("/api/ab-stats")
def ab_stats():
    """Estatísticas de todos os experimentos A/B."""
    return ABTest.get_stats()


@app.post("/api/ab-stats/reset")
def ab_stats_reset(body: dict):
    """Reativa todas as variantes de um experimento (reset para novo ciclo)."""
    experiment = body.get("experiment", "").strip()
    if not experiment:
        raise HTTPException(status_code=400, detail="experiment obrigatório")
    from .models import DB_PATH
    import sqlite3
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "UPDATE ab_variants SET active=1 WHERE experiment=?", (experiment,)
    )
    conn.commit()
    conn.close()
    AuditLog.log("ab_reset", actor="operador", details={"experiment": experiment})
    return {"reset": experiment}


# ── Frontend / saúde ───────────────────────────────────────────────────────
@app.get("/health")
def health():
    return {"status": "ok", "service": "ImagenAI Board",
            "zapi_configured": ZAPI_CONFIGURED}


@app.get("/")
def root():
    """Dashboard completo (monitor + board)."""
    return FileResponse(BASE_DIR / "dashboard.html")
