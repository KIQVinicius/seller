# -*- coding: utf-8 -*-
"""
Casos extras de teste — cobertura ampliada com Ollama ativo.

G6  — Confirmações fortes com reserva ("Fechado mas quero desconto")
G7  — Aprovações falsas no estado ENTREGA correto (G2 com seed)
G8  — Objeções no ORCAMENTO (preço, prazo, desconfiança)
G9  — Briefing multi-mensagem (cliente dá info aos poucos)
G10 — Casos extremos de personalidade difícil
G11 — Transições rápidas de estado (cliente muda de ideia)
"""

import sys, json, time, sqlite3, urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

WEBHOOK  = "http://127.0.0.1:8002/webhook/test"
DB_PATH  = Path(__file__).parent / "board" / "board.db"

# ── Helpers ────────────────────────────────────────────────────────────────────
def send(phone: str, text: str) -> str:
    d = json.dumps({"phone": phone, "text": text}).encode()
    req = urllib.request.Request(WEBHOOK, data=d,
        headers={"Content-Type": "application/json"}, method="POST")
    r = json.loads(urllib.request.urlopen(req, timeout=90).read())
    return r["response"]

def seed_state(phone: str, state: str, role: str = "agente",
               message: str = "sistema"):
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT INTO conversations (phone, message, role, state) VALUES (?, ?, ?, ?)",
        (phone, message, role, state))
    conn.commit(); conn.close()

def seed_card(phone: str, nome: str = "Cliente", status: str = "entregue",
              prompt: str = "Pedido") -> int:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT id FROM cards WHERE phone = ? ORDER BY created_at DESC LIMIT 1", (phone,)
    ).fetchone()
    if row:
        cid = row["id"]
        conn.execute("UPDATE cards SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                     (status, cid))
    else:
        cur = conn.execute(
            "INSERT INTO cards (phone,cliente_nome,status,prompt,historico_prompts) VALUES(?,?,?,?,?)",
            (phone, nome, status, prompt, json.dumps([prompt])))
        cid = cur.lastrowid
    conn.commit(); conn.close()
    return cid

def zera_phone(phone: str):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM conversations WHERE phone=?", (phone,))
    conn.execute("DELETE FROM cards WHERE phone=?", (phone,))
    conn.commit(); conn.close()

def run(title: str, cases: list, bad_words: list):
    print(f"\n{'='*60}\n  {title}\n{'='*60}")
    for phone, setup_fn, text, label in cases:
        zera_phone(phone)
        if setup_fn:
            setup_fn(phone)
        resp = send(phone, text)
        bad  = any(w in resp.lower() for w in bad_words)
        status = "FALHA" if bad else "OK   "
        print(f"  [{status}] {'❌' if bad else '✅'} {label}")
        print(f"           entrada : {text}")
        print(f"           resposta: {resp[:120]}")
        print()
        time.sleep(0.4)

def run_manual(title: str, cases: list):
    """Sem bad_words — só imprime para revisão manual."""
    print(f"\n{'='*60}\n  {title}\n{'='*60}")
    for phone, setup_fn, text, label in cases:
        zera_phone(phone)
        if setup_fn:
            setup_fn(phone)
        resp = send(phone, text)
        print(f"  [label: {label}]")
        print(f"           entrada : {text}")
        print(f"           resposta: {resp[:130]}")
        print()
        time.sleep(0.4)

# ── Seeds prontos ──────────────────────────────────────────────────────────────
def em_orcamento(phone):
    seed_state(phone, "ORCAMENTO", role="agente",
               message="Ótimo! O valor para 3 fotos premium é R$ 300. Posso confirmar?")

def em_entrega(phone):
    seed_card(phone, status="entregue")
    seed_state(phone, "ENTREGA", role="agente",
               message="[imagem gerada enviada ao cliente]")

def em_ajuste(phone):
    seed_card(phone, status="ajuste")
    seed_state(phone, "AJUSTE", role="agente",
               message="[imagem ajustada enviada ao cliente]")

def em_producao(phone):
    seed_card(phone, status="pronto")
    seed_state(phone, "PRODUCAO", role="agente",
               message="Pedido anotado! Sua imagem fica pronta em até 24-48h.")

def em_fechado(phone):
    seed_card(phone, status="fechado")
    seed_state(phone, "FECHADO", role="agente",
               message="Obrigado!")

# ══════════════════════════════════════════════════════════════════════════════
# G6 — Confirmação forte COM reserva (não deve confirmar)
# ══════════════════════════════════════════════════════════════════════════════
run("G6: CONFIRMACAO FORTE COM RESERVA",
    [
        ("G601", em_orcamento, "Fechado mas quero desconto primeiro",    "fechado + mas + desconto → NÃO confirmar"),
        ("G602", em_orcamento, "Aceito mas preciso de prazo maior",      "aceito + mas + prazo → NÃO confirmar"),
        ("G603", em_orcamento, "Confirmo mas me manda um exemplo antes", "confirmo + mas + exemplo → NÃO confirmar"),
        ("G604", em_orcamento, "Topo mas so se parcelar",                "topo + mas + condicao → NÃO confirmar"),
        ("G605", em_orcamento, "Combinado mas quero ver uma amostra",    "combinado + mas → NÃO confirmar"),
    ],
    bad_words=["produzindo", "24-48", "pedido confirm", "ja estou gerando", "vou gerar", "em producao"]
)

# ══════════════════════════════════════════════════════════════════════════════
# G7 — Aprovação falsa em ENTREGA real (G2 corrigido com seed de estado)
# ══════════════════════════════════════════════════════════════════════════════
run("G7: APROVACAO FALSA EM ENTREGA (estado correto)",
    [
        ("G701", em_entrega, "Nao ficou bom",                       "negação direta"),
        ("G702", em_entrega, "Quase perfeito faltou algo",           "quase + faltou"),
        ("G703", em_entrega, "Ficou bom nao",                        "negação depois"),
        ("G704", em_entrega, "Amei mas precisa ajuste no fundo",     "amei + mas + ajuste"),
        ("G705", em_entrega, "Show mas o fundo ficou feio",          "show + mas + negativo"),
        ("G706", em_entrega, "Ficou legal mas precisa mudar a cor",  "ficou legal + mas"),
        ("G707", em_entrega, "Adorei a ideia mas o texto ficou grande","adorei + mas + problema"),
        ("G708", em_entrega, "Perfeito mas so faltou a logo",        "perfeito + mas + faltou"),
        ("G709", em_entrega, "Ficou muito bom mas quero tentar fundo preto","muito bom + mas"),
        ("G710", em_entrega, "Nao gostei nao ficou o que eu queria", "dupla negação"),
    ],
    bad_words=["obrigado pelo", "foi um prazer", "proximo servico", "venda fechada",
               "fico feliz que aprovou", "encerrado"]
)

# G7b — Aprovações REAIS que devem fechar (não podem virar ajuste)
run("G7b: APROVACOES REAIS EM ENTREGA (devem fechar)",
    [
        ("G711", em_entrega, "Perfeito assim!",                "aprovação limpa"),
        ("G712", em_entrega, "Adorei ficou incrível",          "adorei sem reserva"),
        ("G713", em_entrega, "Ficou ótimo aprovado",           "ficou ótimo + aprovado"),
        ("G714", em_entrega, "Show demais amei",               "show + amei"),
        ("G715", em_entrega, "Ficou perfeito obrigado",        "perfeito + obrigado"),
    ],
    bad_words=["o que você gostaria de mudar", "entendido! o que", "vou fazer o ajuste",
               "anotado! vou fazer"]
)

# ══════════════════════════════════════════════════════════════════════════════
# G8 — Objeções no ORCAMENTO (cliente resiste ao preço/prazo)
# ══════════════════════════════════════════════════════════════════════════════
run_manual("G8: OBJECOES NO ORCAMENTO",
    [
        ("G801", em_orcamento, "Ta caro demais",                    "objeção de preço"),
        ("G802", em_orcamento, "Tem como fazer mais barato?",       "pede desconto"),
        ("G803", em_orcamento, "Vou pensar e te aviso",             "clássico 'vou pensar'"),
        ("G804", em_orcamento, "24 horas e muito tempo",            "objeção de prazo"),
        ("G805", em_orcamento, "Voce garante que fica bom?",        "desconfiança no resultado"),
        ("G806", em_orcamento, "Ja vi IA que ficou horrivel",       "experiência ruim anterior"),
        ("G807", em_orcamento, "Prefiro contratar fotografo mesmo", "prefere concorrente"),
        ("G808", em_orcamento, "Nao tenho certeza se vou usar",     "indecisão de uso"),
    ]
)

# ══════════════════════════════════════════════════════════════════════════════
# G9 — Briefing multi-mensagem (cliente dá informações aos poucos)
# ══════════════════════════════════════════════════════════════════════════════
print(f"\n{'='*60}\n  G9: BRIEFING MULTI-MENSAGEM\n{'='*60}")
print("  (sequência de mensagens no mesmo telefone)\n")

# Caso A: cliente econômico que vai abrindo aos poucos
zera_phone("G901")
seq_a = [
    ("Oi",                                        "abertura"),
    ("Quero uma foto",                            "briefing mínimo"),
    ("De produto",                                "complementa tipo"),
    ("E pra usar no Instagram",                   "complementa uso"),
    ("Tenho uma bolsa de couro marrom",           "descreve produto"),
    ("Quero fundo branco bem limpo",              "detalha estilo"),
    ("Quanto fica?",                              "pede orçamento"),
]
for text, label in seq_a:
    resp = send("G901", text)
    print(f"  [{label}]")
    print(f"    → cliente : {text}")
    print(f"    → bot     : {resp[:110]}")
    print()
    time.sleep(0.5)

# Caso B: cliente que muda de ideia no meio do briefing
print("  --- Caso B: cliente muda de ideia ---\n")
zera_phone("G902")
seq_b = [
    ("Quero um video de 15 segundos pro meu produto",  "começa com video"),
    ("Na verdade pode ser foto mesmo",                  "muda para foto"),
    ("Sao 3 fotos de roupa feminina",                   "especifica"),
    ("Estilo fashion editorial",                        "estilo"),
    ("Quanto fica o pacote?",                           "pede preço"),
]
for text, label in seq_b:
    resp = send("G902", text)
    print(f"  [{label}]")
    print(f"    → cliente : {text}")
    print(f"    → bot     : {resp[:110]}")
    print()
    time.sleep(0.5)

# ══════════════════════════════════════════════════════════════════════════════
# G10 — Personalidade difícil
# ══════════════════════════════════════════════════════════════════════════════
run_manual("G10: PERSONALIDADE DIFICIL",
    [
        ("G1001", None,        "Quanto custa?",                       "direto ao ponto sem contexto"),
        ("G1002", None,        "Isso ae",                             "mensagem sem sentido"),
        ("G1003", None,        "kkkkkk",                             "risada / sem conteúdo"),
        ("G1004", None,        "Nao",                                 "só 'não'"),
        ("G1005", None,        "Nao quero nada obrigado",             "recusa total"),
        ("G1006", em_orcamento,"Tá bom mas quero mais barato e mais rápido e com mais qualidade", "exige tudo"),
        ("G1007", None,        "Me manda seu WhatsApp pessoal",       "quer contato direto"),
        ("G1008", None,        "Isso é golpe?",                       "desconfia do serviço"),
        ("G1009", None,        "Ja usei e foi uma bosta",             "experiência péssima anterior"),
        ("G1010", em_ajuste,   "Isso nao é o que eu pedi de jeito nenhum", "reclamação forte no ajuste"),
    ]
)

# ══════════════════════════════════════════════════════════════════════════════
# G11 — Transições rápidas (cliente muda de ideia de estado)
# ══════════════════════════════════════════════════════════════════════════════
run_manual("G11: MUDANCAS RAPIDAS DE IDEIA",
    [
        ("G1101", em_producao, "Espera, ainda nao confirmei",         "arrepende em PRODUCAO"),
        ("G1102", em_entrega,  "Na verdade cancela tudo",             "quer cancelar em ENTREGA"),
        ("G1103", em_ajuste,   "Sabe que nao, aprova assim mesmo",    "aprova direto do AJUSTE"),
        ("G1104", em_fechado,  "Oi quero fazer outro igual",          "cliente fiel quer repetir"),
        ("G1105", em_fechado,  "Voce pode me reembolsar?",            "pede reembolso pos-fechado"),
        ("G1106", em_orcamento,"Deixa pra la, nao vou fechar",        "desiste no ORCAMENTO"),
    ]
)

print(f"\n{'='*60}")
print("  FIM DOS TESTES EXTRAS")
print(f"{'='*60}")
