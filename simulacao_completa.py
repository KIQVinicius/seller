# -*- coding: utf-8 -*-
"""
simulacao_completa.py — Simulação de conversas completas para testar o vendedor.

Cobre: cliente novo, briefing, negociação, grátis, pago, multi-imagem, vídeo,
ajustes, aprovações, cobrança, marca d'água, handoff humano e despedida.
"""

import sys
import io
import time
import json
import sqlite3
import urllib.request
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE = Path(__file__).parent
WEBHOOK = "http://localhost:8002/webhook/test"
BOARD   = "http://localhost:8001"


# ── HTTP helpers ─────────────────────────────────────────────────────────────
def _post_json(url, payload, timeout=180):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _get(url, timeout=20):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


def send(phone, text):
    """Envia mensagem do cliente e retorna a resposta do bot."""
    try:
        resp = _post_json(WEBHOOK, {"phone": phone, "text": text})
        return resp.get("response", "[SEM RESPOSTA]")
    except Exception as e:
        return f"[ERRO: {e}]"


def upload_image(card_id, color=(200, 120, 60)):
    """Simula o operador subindo a imagem gerada pelo board."""
    try:
        from PIL import Image
    except ImportError:
        return {"erro": "Pillow não instalado (pip install pillow)"}

    img = Image.new("RGB", (800, 600), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    buf.seek(0)

    boundary = "----SimBoundary"
    body = io.BytesIO()
    body.write(f"--{boundary}\r\n".encode())
    body.write(b'Content-Disposition: form-data; name="file"; filename="sim.jpg"\r\n')
    body.write(b"Content-Type: image/jpeg\r\n\r\n")
    body.write(buf.read())
    body.write(f"\r\n--{boundary}--\r\n".encode())

    req = urllib.request.Request(
        f"{BOARD}/api/cards/{card_id}/upload",
        data=body.getvalue(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"erro": f"Board offline: {e}"}


def confirm_payment(card_id):
    try:
        req = urllib.request.Request(
            f"{BOARD}/api/cards/{card_id}/confirmar_pagamento", data=b"", method="POST"
        )
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"erro": str(e)}


def board_cards():
    return _get(f"{BOARD}/api/board")


def cards_by_phone(phone):
    conn = sqlite3.connect(BASE / "board" / "board.db")
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT id,status,valor,cobrado,prompt FROM cards WHERE phone=? ORDER BY id", (phone,))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows


# ── Print helpers ────────────────────────────────────────────────────────────
def header(txt):
    print("\n" + "=" * 70)
    print(f"  {txt}")
    print("=" * 70)


def turn(phone, client_text):
    print(f"\n👤 CLIENTE: {client_text}")
    t0 = time.time()
    resp = send(phone, client_text)
    dt = time.time() - t0
    print(f"🤖 BOT ({dt:.1f}s): {resp}")
    return resp


def show_cards(phone):
    cards = cards_by_phone(phone)
    print(f"\n   📋 CARDS de {phone}:")
    if not cards:
        print("      (nenhum)")
    for c in cards:
        print(f"      #{c['id']} | {c['status']:22s} | R${c['valor']:3d} | "
              f"cobrado={c['cobrado']} | {(c['prompt'] or '')[:45]}")


def op_action(txt):
    print(f"\n   🛠️  OPERADOR: {txt}")


# ══════════════════════════════════════════════════════════════════════════
# SIMULAÇÃO
# ══════════════════════════════════════════════════════════════════════════

def zerar_db():
    conn = sqlite3.connect(BASE / "board" / "board.db")
    conn.execute("DELETE FROM conversations")
    conn.execute("DELETE FROM cards")
    try:
        conn.execute("DELETE FROM client_profiles")
    except Exception:
        pass
    conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('conversations','cards')")
    conn.commit()
    conn.close()
    print("DB zerado.\n")


def cenario_1_cliente_novo_gratis():
    """Cliente novo → briefing → grátis → entrega → ajuste → fechamento."""
    header("CENÁRIO 1 — Cliente novo, primeiro pedido GRÁTIS, com ajuste")
    p = "5511900000001"

    turn(p, "oi")
    turn(p, "o que vcs fazem?")
    turn(p, "ah legal, eu tenho uma loja de tênis")
    turn(p, "queria uma foto profissional de um tênis meu pra postar no instagram")
    turn(p, "é um tênis de corrida branco, queria fundo clean, estilo minimalista")
    turn(p, "só uma foto por enquanto")
    turn(p, "quanto fica?")
    turn(p, "fechado, pode fazer")
    show_cards(p)

    # Operador entrega
    cards = cards_by_phone(p)
    if cards:
        op_action(f"Subindo imagem do card #{cards[0]['id']}")
        res = upload_image(cards[0]["id"], color=(230, 230, 230))
        print(f"      → {res.get('status', res)}")
    show_cards(p)

    # Cliente pede ajuste
    turn(p, "achei que o fundo ficou meio cinza, queria mais branco")
    show_cards(p)

    cards = cards_by_phone(p)
    if cards:
        op_action(f"Re-subindo imagem ajustada do card #{cards[0]['id']}")
        res = upload_image(cards[0]["id"], color=(255, 255, 255))
        print(f"      → {res.get('status', res)}")

    turn(p, "agora sim ficou perfeito, adorei")
    show_cards(p)
    return p


def cenario_2_cliente_volta_negocia(p):
    """Mesmo cliente volta → pedido pago → negocia preço → multi-imagem."""
    header("CENÁRIO 2 — Cliente recorrente, 2 imagens, negociação pesada de preço")

    turn(p, "oi, gostei muito da foto, queria fazer mais")
    turn(p, "queria 2 fotos agora, do mesmo tênis mas em ângulos diferentes")
    turn(p, "quanto fica as duas?")
    turn(p, "nossa, tá caro")
    turn(p, "faz por 60 as duas?")
    turn(p, "ainda tá puxado pra mim, consegue um precinho melhor?")
    turn(p, "70 nas duas e fecho agora")
    turn(p, "beleza, fechado então")
    show_cards(p)

    # Operador entrega as 2 (pagas → marca d'água → aguardando_pagamento)
    cards = [c for c in cards_by_phone(p) if c["status"] == "pronto"]
    for c in cards:
        op_action(f"Subindo imagem PAGA do card #{c['id']} (deve aplicar marca d'água)")
        res = upload_image(c["id"], color=(180, 140, 90))
        print(f"      → status: {res.get('status')} | wm: {res.get('imagem_url')}")
    show_cards(p)

    # Cliente aprova a prévia
    turn(p, "amei as duas ficaram show")
    show_cards(p)

    # Cliente pergunta pagamento
    turn(p, "qual o pix pra pagar?")
    show_cards(p)

    # Operador confirma pagamento de cada card
    cards = [c for c in cards_by_phone(p) if c["status"] == "aguardando_pagamento"]
    for c in cards:
        op_action(f"Confirmando pagamento do card #{c['id']}")
        res = confirm_payment(c["id"])
        print(f"      → {res.get('status', res)}")
    show_cards(p)

    # Cliente aprova final
    turn(p, "perfeito, recebi as duas, ficou excelente")
    show_cards(p)


def cenario_3_video():
    """Cliente novo quer um vídeo — testa briefing de vídeo."""
    header("CENÁRIO 3 — Cliente novo quer VÍDEO (briefing diferente)")
    p = "5511900000002"

    turn(p, "boa tarde")
    turn(p, "vcs fazem video tambem?")
    turn(p, "queria um video curtinho pro reels do meu restaurante")
    turn(p, "uns 10 segundos, mostrando um prato sendo montado")
    turn(p, "pode ser sem som mesmo")
    turn(p, "estilo bem moderno, cores quentes")
    turn(p, "quanto custa isso?")
    turn(p, "fechado")
    show_cards(p)
    return p


def cenario_4_objecoes():
    """Cliente cheio de objeções que quase desiste."""
    header("CENÁRIO 4 — Cliente difícil, muitas objeções")
    p = "5511900000003"

    turn(p, "oi")
    turn(p, "quanto custa uma foto?")
    turn(p, "tá muito caro isso")
    turn(p, "vou pensar")
    turn(p, "não sei se vale a pena")
    turn(p, "não preciso disso agora")
    turn(p, "ah, mas o primeiro é grátis mesmo? sem pegadinha?")
    turn(p, "tá bom então, vou querer testar. é uma foto de um bolo de aniversário")
    turn(p, "fundo colorido, festivo")
    turn(p, "pode fazer")
    show_cards(p)
    return p


def cenario_5_handoff_despedida():
    """Pedido de atendente humano e despedida."""
    header("CENÁRIO 5 — Handoff humano + despedida")
    p = "5511900000004"

    turn(p, "oi")
    turn(p, "quero falar com um atendente humano")
    print("   (deve ter notificado o operador e respondido que vai chamar)")

    # Despedida em estado fechado — usa cliente do cenário 1
    header("CENÁRIO 5b — Despedida do cliente já fechado")
    turn("5511900000001", "obrigado, valeu mesmo!")
    print("   (deve responder curto sem tentar vender)")


def cenario_6_perguntas_pagamento():
    """Cliente faz perguntas variadas sobre pagamento e ajuste."""
    header("CENÁRIO 6 — Perguntas sobre pagamento e custo de ajuste")
    p = "5511900000005"

    turn(p, "oi, como funciona o pagamento de vcs?")
    turn(p, "e ajuste, é cobrado a parte?")
    turn(p, "tem cartão ou só pix?")
    turn(p, "ok, quero uma foto de um relógio então")
    turn(p, "fundo preto, estilo luxo")
    turn(p, "fecha")
    show_cards(p)


def relatorio_final():
    header("RELATÓRIO FINAL (BANCO DE DADOS DIRETO)")
    conn = sqlite3.connect(BASE / "board" / "board.db")
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM cards ORDER BY id")
    all_cards = [dict(r) for r in c.fetchall()]
    conn.close()

    by_status: dict = {}
    for card in all_cards:
        s = card.get("status", "?")
        by_status.setdefault(s, []).append(card)

    for status, cards in sorted(by_status.items()):
        print(f"\n  [{status.upper()}] — {len(cards)} card(s)")
        for card in cards:
            print(f"    #{card['id']} | {card.get('phone','?')} | R${card.get('valor',0)} | "
                  f"cobrado={card.get('cobrado',0)} | {(card.get('prompt') or '')[:40]}")

    fechados = [c for c in all_cards if c.get("status") == "fechado"]
    pagos    = [c for c in fechados if c.get("valor", 0) > 0]
    gratis   = [c for c in fechados if c.get("valor", 0) == 0]
    print(f"\n  📊 Total fechados    : {len(fechados)}")
    print(f"  💰 Pedidos pagos     : {len(pagos)}")
    print(f"  🎁 Pedidos grátis    : {len(gratis)}")
    print(f"  💵 Valor total       : R$ {sum(c.get('valor',0) for c in pagos)}")

    # Tenta board API também
    try:
        stats = _get(f"{BOARD}/api/stats")
        print(f"\n  🌐 Board API stats:")
        print(f"  💰 Faturamento total : R$ {stats.get('faturamento_total',0)}")
        print(f"  🎯 Ticket médio      : R$ {stats.get('ticket_medio',0)}")
        print(f"  📈 Taxa de conversão : {stats.get('taxa_conversao',0)}%")
    except Exception:
        print("  (Board API offline — estatísticas do DB já mostradas acima)")


if __name__ == "__main__":
    print("╔" + "═" * 68 + "╗")
    print("║         SIMULAÇÃO COMPLETA — VENDEDOR IMAGEMAI                     ║")
    print("╚" + "═" * 68 + "╝\n")

    zerar_db()

    p1 = cenario_1_cliente_novo_gratis()
    cenario_2_cliente_volta_negocia(p1)
    cenario_3_video()
    cenario_4_objecoes()
    cenario_5_handoff_despedida()
    cenario_6_perguntas_pagamento()
    relatorio_final()

    print("\n\n✅ SIMULAÇÃO CONCLUÍDA\n")
