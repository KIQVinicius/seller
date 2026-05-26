# -*- coding: utf-8 -*-
"""
G5 — Ajustes sequenciais: cliente pede vários ajustes, um de cada vez.

Fluxo simulado por caso:
  ENTREGA → ajuste 1 → (re-entrega) → ajuste 2 → (re-entrega) → ... → aprovação

Para testar a máquina de estado corretamente, o script:
  1. Semeia o banco com o estado correto antes de cada mensagem
  2. Envia a mensagem via /webhook/test
  3. Verifica a resposta

Seed de estado: insere diretamente na tabela conversations com o role/state
correto — equivalente ao que o próprio pipeline faz ao salvar mensagens.
"""

import sys, json, time, sqlite3, urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

# ── Config ────────────────────────────────────────────────────────────────────
WEBHOOK = "http://127.0.0.1:8002/webhook/test"
DB_PATH = Path(__file__).parent / "board" / "board.db"

# Palavras que NÃO devem aparecer em resposta de ajuste
AJUSTE_BAD  = ["produzindo", "24-48", "pedido confirm", "ja estou gerando",
               "vou gerar", "em producao", "venda fechada", "obrigado pelo"]

# Palavras que NÃO devem aparecer quando o cliente aprova
FECHADO_BAD = ["produzindo", "24-48", "pedido confirm", "vou gerar"]


# ── Helpers ───────────────────────────────────────────────────────────────────
def send(phone: str, text: str) -> str:
    d = json.dumps({"phone": phone, "text": text}).encode()
    req = urllib.request.Request(
        WEBHOOK, data=d,
        headers={"Content-Type": "application/json"}, method="POST"
    )
    r = json.loads(urllib.request.urlopen(req, timeout=90).read())
    return r["response"]


def seed_state(phone: str, state: str, role: str = "agente",
               message: str = "[imagem gerada enviada ao cliente]"):
    """Insere uma mensagem no histórico para forçar o estado atual do cliente."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT INTO conversations (phone, message, role, state) VALUES (?, ?, ?, ?)",
        (phone, message, role, state)
    )
    conn.commit()
    conn.close()


def seed_card(phone: str, nome: str = "Cliente Teste",
              status: str = "entregue", prompt: str = "Logo empresa") -> int:
    """Cria (ou reutiliza) um card no board para o telefone."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT id FROM cards WHERE phone = ? ORDER BY created_at DESC LIMIT 1", (phone,)
    ).fetchone()
    if row:
        card_id = row["id"]
        conn.execute(
            "UPDATE cards SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, card_id)
        )
    else:
        cur = conn.execute(
            "INSERT INTO cards (phone, cliente_nome, status, prompt, historico_prompts) "
            "VALUES (?, ?, ?, ?, ?)",
            (phone, nome, status, prompt, json.dumps([prompt]))
        )
        card_id = cur.lastrowid
    conn.commit()
    conn.close()
    return card_id


def re_entrega(phone: str):
    """Simula o operador re-entregando a imagem ajustada (estado → ENTREGA)."""
    seed_state(phone, "ENTREGA", role="agente",
               message="[imagem ajustada enviada ao cliente]")
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "UPDATE cards SET status = 'entregue', updated_at = CURRENT_TIMESTAMP "
        "WHERE phone = ?", (phone,)
    )
    conn.commit()
    conn.close()


def zera_phone(phone: str):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM conversations WHERE phone = ?", (phone,))
    conn.execute("DELETE FROM cards WHERE phone = ?", (phone,))
    conn.commit()
    conn.close()


# ── Casos de teste ─────────────────────────────────────────────────────────────
def run_sequencia(phone: str, nome: str, passos: list, verbose: bool = True):
    """
    passos = lista de (tipo, texto, descricao)
    tipo:
      "ajuste"    → envia mensagem esperando resposta de ajuste (não aprovação)
      "aprovacao" → envia mensagem esperando fechamento
      "re-entrega"→ simula nova entrega (sem mensagem ao bot, só seed)
    """
    zera_phone(phone)
    # Semeia estado inicial: imagem acabou de ser entregue
    seed_card(phone, nome, status="entregue")
    seed_state(phone, "ENTREGA")

    falhas = 0
    total  = 0

    if verbose:
        print(f"\n  📱 {phone} — {nome}")
        print(f"  {'─'*56}")

    for tipo, texto, desc in passos:
        if tipo == "re-entrega":
            re_entrega(phone)
            if verbose:
                print(f"  [RE-ENTREGA] {desc}")
            time.sleep(0.2)
            continue

        resp = send(phone, texto)
        time.sleep(0.4)

        if tipo == "ajuste":
            bad = any(w in resp.lower() for w in AJUSTE_BAD)
        else:  # aprovacao
            bad = any(w in resp.lower() for w in FECHADO_BAD)

        status = "FALHA" if bad else "OK   "
        if bad:
            falhas += 1
        total += 1

        if verbose:
            flag = "❌" if bad else "✅"
            print(f"  [{status}] {flag} {desc}")
            print(f"           ↳ entrada : {texto}")
            print(f"           ↳ resposta: {resp[:120]}")
            print()

    return total, falhas


# ── G5 — Sequências ───────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print("  G5: AJUSTES SEQUENCIAIS")
print("=" * 60)

resultados = []

# ── Caso A: 3 ajustes específicos, cada um numa mensagem ──────────────────────
resultados.append(run_sequencia(
    phone="A001", nome="3 ajustes específicos",
    passos=[
        ("ajuste",     "Muda o fundo para branco",         "ajuste 1 — fundo"),
        ("re-entrega", "",                                  "operador entregou v2"),
        ("ajuste",     "Agora deixa o texto maior",         "ajuste 2 — texto"),
        ("re-entrega", "",                                  "operador entregou v3"),
        ("ajuste",     "Tira a sombra do produto",          "ajuste 3 — sombra"),
        ("re-entrega", "",                                  "operador entregou v4"),
        ("aprovacao",  "Perfeito assim, adorei!",           "aprovação final"),
    ]
))

# ── Caso B: ajuste vago → seguido de ajuste específico ────────────────────────
resultados.append(run_sequencia(
    phone="A002", nome="vago → específico",
    passos=[
        ("ajuste",     "Não ficou bom",                     "ajuste 1 — vago"),
        ("ajuste",     "Quero o fundo preto",               "ajuste 2 — específico"),
        ("re-entrega", "",                                  "operador entregou v2"),
        ("aprovacao",  "Ficou ótimo agora!",                "aprovação final"),
    ]
))

# ── Caso C: alternância vago/específico/vago ───────────────────────────────────
resultados.append(run_sequencia(
    phone="A003", nome="alternância vago/específico",
    passos=[
        ("ajuste",     "Algo está errado",                  "ajuste 1 — vago"),
        ("ajuste",     "Coloca o logo no canto direito",    "ajuste 2 — específico"),
        ("re-entrega", "",                                  "operador entregou v2"),
        ("ajuste",     "Ainda não ficou certo",             "ajuste 3 — vago"),
        ("ajuste",     "Aumenta o tamanho do logo",         "ajuste 4 — específico"),
        ("re-entrega", "",                                  "operador entregou v3"),
        ("aprovacao",  "Agora sim ficou lindo",             "aprovação final"),
    ]
))

# ── Caso D: aprovação com ressalva (NÃO deve fechar) ──────────────────────────
resultados.append(run_sequencia(
    phone="A004", nome="falsa aprovação com ressalva",
    passos=[
        ("ajuste",     "Ficou bom mas o fundo tá errado",   "aprovação falsa — bot deve pedir ajuste"),
        ("ajuste",     "Amei mas precisa de um pequeno ajuste", "aprovação falsa 2 — ainda não fechou"),
        ("re-entrega", "",                                  "operador entregou v2"),
        ("aprovacao",  "Perfeito! Aprovado assim",          "aprovação real"),
    ]
))

# ── Caso E: muitos ajustes seguidos sem re-entrega (estado AJUSTE → AJUSTE) ───
resultados.append(run_sequencia(
    phone="A005", nome="chuva de pedidos no AJUSTE",
    passos=[
        ("ajuste",     "Muda o fundo para azul escuro",     "ajuste 1"),
        ("ajuste",     "E o texto deixa em branco",         "ajuste 2 — ainda em ajuste"),
        ("ajuste",     "Aumenta a logo também",             "ajuste 3 — ainda em ajuste"),
        ("ajuste",     "Adiciona uma borda fina dourada",   "ajuste 4 — ainda em ajuste"),
        ("re-entrega", "",                                  "operador entregou v2"),
        ("aprovacao",  "Ficou incrível, aprovado!",         "aprovação final"),
    ]
))

# ── Caso F: desistência no meio dos ajustes ───────────────────────────────────
resultados.append(run_sequencia(
    phone="A006", nome="desistência no meio dos ajustes",
    passos=[
        ("ajuste",     "Troca o fundo para gradiente",      "ajuste 1"),
        ("re-entrega", "",                                  "operador entregou v2"),
        ("ajuste",     "Não gostei, cancela",               "desistência — bot deve tentar reverter"),
    ]
))


# ── Resumo final ──────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print("  RESUMO G5")
print("=" * 60)

total_geral, falhas_geral = 0, 0
nomes = [
    "3 ajustes específicos",
    "vago → específico",
    "alternância vago/específico",
    "falsa aprovação com ressalva",
    "chuva de pedidos no AJUSTE",
    "desistência no meio dos ajustes",
]
for i, (total, falhas) in enumerate(resultados):
    ok = total - falhas
    icone = "✅" if falhas == 0 else "❌"
    print(f"  {icone} Caso {chr(65+i)} ({nomes[i]}): {ok}/{total} OK")
    total_geral  += total
    falhas_geral += falhas

print(f"\n  Total: {total_geral - falhas_geral}/{total_geral} OK "
      f"| {falhas_geral} falha(s)")
print("=" * 60)
