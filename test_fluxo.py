# -*- coding: utf-8 -*-
"""Teste completo de todos os fluxos do pipeline."""

import asyncio, sys, os, sqlite3

if sys.platform == "win32":
    os.system("chcp 65001 > nul 2>&1")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

import logging
logging.disable(logging.CRITICAL)  # silencia todos os logs durante o teste

sys.path.insert(0, ".")
from dotenv import load_dotenv
load_dotenv(".env")

from crew.pipeline_simple import process_whatsapp_message
from board.models import Conversation, Card, ClientProfile

# ── helpers ──────────────────────────────────────────────────────────────────
PASS = 0
FAIL = 0
SECTION = ""

def clean(phone):
    conn = sqlite3.connect("board/board.db")
    conn.execute("DELETE FROM conversations WHERE phone=?", (phone,))
    conn.execute("DELETE FROM client_profiles WHERE phone=?", (phone,))
    conn.execute("DELETE FROM cards WHERE phone=?", (phone,))
    conn.commit()
    conn.close()


class W:
    def __init__(self, phone, text, media_type="text", media_url="", sender_name="Cliente"):
        self.phone = phone
        self.text = text
        self.media_type = media_type
        self.media_url = media_url
        self.sender_name = sender_name
        self.message_id = None


async def msg(phone, text, media_type="text", media_url=""):
    return await process_whatsapp_message(W(phone, text, media_type, media_url))


def check(label, resp, must_contain=None, must_not=None, state=None, phone=None, value=None):
    global PASS, FAIL
    ok = True
    reasons = []
    r = (str(resp) if resp is not None else "").lower()

    if must_contain:
        for kw in (must_contain if isinstance(must_contain, list) else [must_contain]):
            if kw.lower() not in r:
                ok = False
                reasons.append(f"faltou [{kw}]")

    if must_not:
        for kw in (must_not if isinstance(must_not, list) else [must_not]):
            if kw.lower() in r:
                ok = False
                reasons.append(f"nao deveria ter [{kw}]")

    if state and phone:
        cur = Conversation.get_current_state(phone)
        if cur != state:
            ok = False
            reasons.append(f"estado esperado={state} atual={cur}")

    if value is not None:
        if str(resp) != str(value):
            ok = False
            reasons.append(f"esperado={value} recebido={resp}")

    sym = "PASS" if ok else "FAIL"
    if ok:
        PASS += 1
    else:
        FAIL += 1

    note = " | ".join(reasons)
    print(f"  [{sym}] {label}" + (f"  <<< {note}" if note else ""))
    if not ok and resp:
        preview = str(resp)[:150].replace("\n", " ")
        print(f"         resp: {preview}")


def section(title):
    global SECTION
    SECTION = title
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


# ── TESTES ────────────────────────────────────────────────────────────────────

async def run():
    # ═══════════════════════════════════════════════════════════════════
    section("1. OPT-OUT LGPD")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000001"; clean(p)

    r = await msg(p, "para de me chamar")
    check("opt-out registrado", r, must_contain="remover")

    r2 = await msg(p, "oi quero comprar")
    check("silencio total apos opt-out", r2, value="")

    # ═══════════════════════════════════════════════════════════════════
    section("2. CONTEUDO IMPROPRIO")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000002"; clean(p)

    r = await msg(p, "quero foto porno de produto")
    check("bloqueio conteudo improprio", r, must_contain="fora do que produzimos")
    check("nao responde normalmente", r, must_not="grátis")

    # ═══════════════════════════════════════════════════════════════════
    section("3. FLUXO ORGANICO COMPLETO — PRIMEIRO PEDIDO GRATIS")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000003"; clean(p)

    r = await msg(p, "oi vi sua propaganda")
    check("3.1 pede nome", r, must_contain="chamar", state="INICIANDO", phone=p)

    r = await msg(p, "me chamo Bruno")
    check("3.2 salva nome, inicia briefing", r, must_not="chamar", state="BRIEFING", phone=p)
    check("3.3 nome persistido", ClientProfile.get_nome(p), must_contain="Bruno")

    r = await msg(p, "quero foto de produto de tenis para minha loja no instagram")
    check("3.4 coleta briefing sem mencionar pix", r,
          must_not=["pix", "pagamento", "watermark", "marca d"], state="BRIEFING", phone=p)

    r = await msg(p, "sim pode fazer")
    check("3.5 confirmacao, vai PRODUCAO", r,
          must_contain="24h", must_not=["pix", "marca d", "watermark"], state="PRODUCAO", phone=p)

    card = Card.get_active_by_phone(p)
    check("3.6 card criado com status=pronto", card["status"] if card else "nenhum", value="pronto")
    check("3.7 card gratis valor=0", card["valor"] if card else 99, value=0)

    # Operador entrega (sem watermark pois gratis)
    if card:
        conn = sqlite3.connect("board/board.db")
        conn.execute("UPDATE cards SET status='entregue' WHERE id=?", (card["id"],))
        conn.commit(); conn.close()
    Conversation.save_message(p, "[imagem entregue]", "agente", "ENTREGA")

    r = await msg(p, "amei ficou perfeito")
    check("3.8 aprovacao gratis vai direto FECHADO", r,
          must_not=["pix", "watermark", "marca d", "aguardando"], state="FECHADO", phone=p)

    card2 = Card.get_by_phone(p)
    check("3.9 card status=fechado", card2["status"] if card2 else "nenhum", value="fechado")

    # ═══════════════════════════════════════════════════════════════════
    section("4. AJUSTES — especifico, vago e limite gratis")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000004"; clean(p)
    ClientProfile.save_nome(p, "Ana")

    conn = sqlite3.connect("board/board.db")
    conn.execute(
        "INSERT INTO cards (phone,cliente_nome,status,prompt,valor,cobrado,num_ajustes) VALUES (?,?,?,?,0,0,0)",
        (p, "Ana", "entregue", "foto produto")
    )
    cid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit(); conn.close()
    Conversation.save_message(p, "[imagem entregue]", "agente", "ENTREGA")

    r = await msg(p, "muda o fundo para branco")
    check("4.1 ajuste especifico confirmado", r, must_contain="anotado", state="AJUSTE", phone=p)
    check("4.2 contador ajuste=1", Card.get_num_ajustes(cid), value=1)

    conn = sqlite3.connect("board/board.db")
    conn.execute("UPDATE cards SET status='entregue' WHERE id=?", (cid,))
    conn.commit(); conn.close()
    Conversation.save_message(p, "[imagem v2 entregue]", "agente", "ENTREGA")

    r = await msg(p, "nao gostei")
    check("4.3 ajuste vago pergunta elemento", r, must_contain="mudar", state="AJUSTE", phone=p)
    check("4.4 contador ajuste=2", Card.get_num_ajustes(cid), value=2)

    conn = sqlite3.connect("board/board.db")
    conn.execute("UPDATE cards SET status='entregue' WHERE id=?", (cid,))
    conn.commit(); conn.close()
    Conversation.save_message(p, "[imagem v3 entregue]", "agente", "ENTREGA")

    r = await msg(p, "tira a sombra")
    check("4.5 3o ajuste bloqueado (limite=2)", r,
          must_contain=["ajustes", "pedido completo"])

    # ═══════════════════════════════════════════════════════════════════
    section("5. ADS — 1 FOTO (gratis simples, sem pending)")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000005"; clean(p)

    r = await msg(p, "Ola! Meu nome e Pedro. 🔹 Tipo: foto de produto 🔹 Quantidade: 1 foto 🔹 Prazo: 24h")
    check("5.1 deteccao ads 1 foto", r,
          must_contain=["conta", "pedro"], must_not="chamar", state="BRIEFING", phone=p)

    pend = ClientProfile.get_ads_pending(p)
    check("5.2 sem pending para 1 foto", "none" if pend is None else "tem_pending", value="none")

    # ═══════════════════════════════════════════════════════════════════
    section("6. ADS — 5 FOTOS (1 gratis + 4 pagas)")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000006"; clean(p)

    r = await msg(p, "Ola! Meu nome e Julia. 🔹 Tipo: foto de produto 🔹 Quantidade: 1 a 5 fotos 🔹 Prazo: urgente")
    check("6.1 resposta explica 1a gratis + restantes pagas", r,
          must_contain=["primeira foto", "100% grátis", "4 foto"], must_not="chamar")

    pend = ClientProfile.get_ads_pending(p)
    check("6.2 ads_pending_qty=4", pend["qty"] if pend else 0, value=4)
    check("6.3 ads_pending_tipo salvo", pend["tipo"] if pend else "", must_contain="produto")

    # Simula operador entregando a foto gratis (sem watermark)
    conn = sqlite3.connect("board/board.db")
    conn.execute(
        "INSERT INTO cards (phone,cliente_nome,status,prompt,valor,cobrado) VALUES (?,?,?,?,0,0)",
        (p, "Julia", "entregue", "foto produto")
    )
    conn.commit(); conn.close()
    Conversation.save_message(p, "[imagem entregue sem watermark]", "agente", "ENTREGA")

    r = await msg(p, "amei ficou otimo")
    check("6.4 aprovacao oferece 4 fotos restantes", r,
          must_contain=["4 foto", "R$ 50", "continuar"], state="FECHADO", phone=p)

    r2 = await msg(p, "sim quero continuar com as outras")
    check("6.5 confirmacao cria 4 cards pagos", r2,
          must_contain=["4 foto", "referência"], state="PRODUCAO", phone=p)

    cards_pagos = [c for c in Card.list_by_status("pronto") if c["phone"] == p]
    check("6.6 exatamente 4 cards pronto criados", len(cards_pagos), value=4)

    pend2 = ClientProfile.get_ads_pending(p)
    check("6.7 ads_pending limpo apos confirmacao", "none" if pend2 is None else "tem", value="none")

    # ═══════════════════════════════════════════════════════════════════
    section("6b. ADS — 5 FOTOS — cliente RECUSA restantes (em FECHADO)")
    # ═══════════════════════════════════════════════════════════════════
    # Simula: free photo aprovada → estado FECHADO + bot ofereceu restantes
    p = "5500000000006b"; clean(p)
    ClientProfile.save_nome(p, "Sofia")
    ClientProfile.save_ads_pending(p, 3, "foto de produto")
    # Estado já em FECHADO (foto grátis aprovada)
    Conversation.save_message(p, "amei", "cliente", "FECHADO")
    Conversation.save_message(p, "Que ótimo! Quer continuar com as outras 3 fotos?", "agente", "FECHADO")

    r = await msg(p, "nao obrigado, agora nao")
    check("6b.1 recusa em FECHADO limpa pending", r, must_contain=["problema", "chamar"])
    pend3 = ClientProfile.get_ads_pending(p)
    check("6b.2 pending zerado apos recusa", "none" if pend3 is None else "tem", value="none")

    # ═══════════════════════════════════════════════════════════════════
    section("7. FLUXO PAGO — CLIENTE RECORRENTE")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000007"; clean(p)
    ClientProfile.save_nome(p, "Marcos")

    conn = sqlite3.connect("board/board.db")
    conn.execute(
        "INSERT INTO cards (phone,cliente_nome,status,prompt,valor,cobrado) VALUES (?,?,?,?,50,1)",
        (p, "Marcos", "fechado", "foto anterior")
    )
    conn.commit(); conn.close()
    Conversation.save_message(p, "oi quero outra foto", "cliente", "FECHADO")
    Conversation.save_message(p, "ola marcos!", "agente", "FECHADO")

    r = await msg(p, "quero mais uma foto de produto")
    check("7.1 briefing cliente recorrente (nao pede nome)", r,
          must_not=["chamar", "primeiro pedido grátis"])

    r = await msg(p, "sim pode fazer")
    check("7.2 confirmacao pago, PRODUCAO", r, must_contain="24h", state="PRODUCAO", phone=p)

    card_p = Card.get_active_by_phone(p)
    check("7.3 card valor=50", card_p["valor"] if card_p else 0, value=50)

    # Operador entrega com watermark
    if card_p:
        conn = sqlite3.connect("board/board.db")
        conn.execute("UPDATE cards SET status='entregue' WHERE id=?", (card_p["id"],))
        conn.commit(); conn.close()
    Conversation.save_message(p, "[imagem entregue com watermark]", "agente", "ENTREGA")

    r = await msg(p, "aprovado pode mandar")
    check("7.4 aprovacao pago vai AGUARDANDO_PAGAMENTO", r,
          must_contain=["pix", "R$"], state="AGUARDANDO_PAGAMENTO", phone=p)

    r = await msg(p, "qual a chave pix mesmo")
    check("7.5 repete chave pix quando pergunta", r,
          must_contain=["ksoares1401", "R$"], state="AGUARDANDO_PAGAMENTO", phone=p)

    # ═══════════════════════════════════════════════════════════════════
    section("8. NEGOCIACAO DE PRECO (minimo absoluto R$20)")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000008"; clean(p)
    ClientProfile.save_nome(p, "Roberto")

    conn = sqlite3.connect("board/board.db")
    conn.execute(
        "INSERT INTO cards (phone,cliente_nome,status,prompt,valor,cobrado) VALUES (?,?,?,?,50,1)",
        (p, "Roberto", "fechado", "foto anterior")
    )
    conn.commit(); conn.close()
    Conversation.save_message(p, "ta caro", "cliente", "ORCAMENTO")
    Conversation.save_message(p, "entendo, vale cada centavo", "agente", "ORCAMENTO")

    r = await msg(p, "so fecho por 20 reais, nao pago mais que isso")
    check("8.1 aceita R$20 como minimo absoluto", r, must_contain="20")

    # ═══════════════════════════════════════════════════════════════════
    section("9. CANCELAMENTO EM PRODUCAO")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000009"; clean(p)
    ClientProfile.save_nome(p, "Fernanda")

    conn = sqlite3.connect("board/board.db")
    conn.execute(
        "INSERT INTO cards (phone,cliente_nome,status,prompt,valor,cobrado) VALUES (?,?,?,?,0,0)",
        (p, "Fernanda", "pronto", "foto produto")
    )
    conn.commit(); conn.close()
    Conversation.save_message(p, "confirmado", "cliente", "PRODUCAO")
    Conversation.save_message(p, "anotado, em 24h", "agente", "PRODUCAO")

    r = await msg(p, "desisti pode cancelar")
    check("9.1 nao aceita cancelamento — tenta reverter", r,
          must_not="cancelado", state="ORCAMENTO", phone=p)

    # ═══════════════════════════════════════════════════════════════════
    section("10. INTERESSE B2B / POS_VENDAS")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000010"; clean(p)
    ClientProfile.save_nome(p, "Carlos")

    conn = sqlite3.connect("board/board.db")
    conn.execute(
        "INSERT INTO cards (phone,cliente_nome,status,prompt,valor,cobrado) VALUES (?,?,?,?,0,0)",
        (p, "Carlos", "fechado", "foto produto")
    )
    conn.commit(); conn.close()
    Conversation.save_message(p, "amei", "cliente", "FECHADO")
    Conversation.save_message(p, "fico feliz!", "agente", "FECHADO")

    r = await msg(p, "quero ter isso no meu negocio como funciona")
    check("10.1 b2b detectado, conecta time", r,
          must_contain=["conectar", "time"], state="POS_VENDAS", phone=p)

    r2 = await msg(p, "oi tudo bem")  # bot continua ativo no pos_vendas
    check("10.2 bot continua ativo em POS_VENDAS (nao silencia)", r2, must_not="")

    # ═══════════════════════════════════════════════════════════════════
    section("11. PEDIDO DE ATENDENTE HUMANO")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000011"; clean(p)
    ClientProfile.save_nome(p, "Test")
    Conversation.save_message(p, "oi", "cliente", "BRIEFING")
    Conversation.save_message(p, "ola!", "agente", "BRIEFING")

    r = await msg(p, "quero falar com um atendente humano")
    check("11.1 redireciona para atendente", r, must_contain="atendente")

    # ═══════════════════════════════════════════════════════════════════
    section("12. TIMEOUT DE CONVERSA (48h)")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000012"; clean(p)
    ClientProfile.save_nome(p, "Test")

    conn = sqlite3.connect("board/board.db")
    conn.execute(
        "INSERT INTO conversations (phone,message,role,state,created_at) VALUES (?,?,?,?,datetime('now','-3 days'))",
        (p, "quero uma foto", "cliente", "BRIEFING")
    )
    conn.execute(
        "INSERT INTO conversations (phone,message,role,state,created_at) VALUES (?,?,?,?,datetime('now','-3 days'))",
        (p, "me conta mais", "agente", "BRIEFING")
    )
    conn.commit(); conn.close()

    r = await msg(p, "oi voltei")
    # Apos timeout, deve tratar como INICIANDO ou BRIEFING (estado resetado)
    cur = Conversation.get_current_state(p)
    check("12.1 timeout reseta para INICIANDO/BRIEFING", cur in ("INICIANDO","BRIEFING"), value=True)

    # ═══════════════════════════════════════════════════════════════════
    section("13. IMAGEM RECEBIDA (referencia de produto)")
    # ═══════════════════════════════════════════════════════════════════
    p = "5500000000013"; clean(p)
    ClientProfile.save_nome(p, "Lucia")
    Conversation.save_message(p, "oi", "cliente", "BRIEFING")
    Conversation.save_message(p, "ola!", "agente", "BRIEFING")

    r = await msg(p, "", media_type="image", media_url="https://example.com/foto.jpg")
    check("13.1 imagem recebida confirmada", r,
          must_contain=["imagem"], must_not="erro", state="BRIEFING", phone=p)

    # ═══════════════════════════════════════════════════════════════════
    # RESULTADO FINAL
    # ═══════════════════════════════════════════════════════════════════
    total = PASS + FAIL
    print(f"\n{'='*60}")
    print(f"  RESULTADO FINAL: {PASS}/{total} aprovados  |  {FAIL} falhou")
    rate = round(PASS / total * 100) if total else 0
    print(f"  Taxa de sucesso: {rate}%")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    asyncio.run(run())
