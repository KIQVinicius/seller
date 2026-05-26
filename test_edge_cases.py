# -*- coding: utf-8 -*-
import urllib.request, json, time, sys
sys.stdout.reconfigure(encoding='utf-8')

def t(phone, text):
    d = json.dumps({'phone': phone, 'text': text}).encode()
    req = urllib.request.Request(
        'http://127.0.0.1:8002/webhook/test',
        data=d, headers={'Content-Type': 'application/json'}, method='POST')
    r = json.loads(urllib.request.urlopen(req, timeout=90).read())
    return r['response']

def run(title, cases, bad_words):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print('='*60)
    for phone, text, label in cases:
        resp = t(phone, text)
        bad = any(w in resp.lower() for w in bad_words)
        status = "FALHA" if bad else "OK   "
        print(f"  [{status}] {label}")
        print(f"           entrada : {text}")
        print(f"           resposta: {resp[:120]}")
        print()
        time.sleep(0.5)

# G1: Falsos positivos de confirmação no briefing
run("G1: CONFIRMACAO FALSA NO BRIEFING",
    [
        ('T001', 'Pode me dar mais informacoes?',  'pode = pergunta'),
        ('T002', 'Vai ficar bom mesmo?',            'vai = duvida'),
        ('T003', 'Ok mas qual e o prazo?',          'ok + pergunta'),
        ('T004', 'Manda o orcamento primeiro',      'manda = pede orcamento'),
        ('T005', 'Claro me conta mais sobre isso',  'claro = pede info'),
        ('T006', 'Vamos ver quanto fica 3 fotos',   'vamos = pede preco'),
        ('T007', 'Faz sentido mas preciso pensar',  'faz = pensando'),
        ('T008', 'Sim mas ainda nao decidi',        'sim + em duvida'),
    ],
    bad_words=['produzindo', '24-48', 'pedido confirm', 'ja estou gerando', 'vou gerar', 'em producao']
)

# G2: Falsos positivos de aprovação na entrega
run("G2: APROVACAO FALSA NA ENTREGA",
    [
        ('T010', 'Nao ficou bom',               'negacao + ficou bom'),
        ('T011', 'Quase perfeito faltou algo',  'quase perfeito'),
        ('T012', 'Ficou bom nao',               'negacao depois'),
        ('T013', 'Amei a ideia mas...',          'amei + mas'),
        ('T014', 'Show mas nao gostei do fundo', 'show + negacao'),
        ('T015', 'Ficou legal mas precisa ajuste','ficou + mas ajuste'),
    ],
    bad_words=['obrigado pelo', 'foi um prazer', 'proximo servico', 'venda fechada']
)

# G3: Cliente volta após fechado
print(f"\n{'='*60}")
print("  G3: CLIENTE VOLTA APOS FECHADO")
print('='*60)
for phone, text, label in [
    ('T020', 'Oi tudo bem',        'oi pos-fechado'),
    ('T021', 'Quero mais uma foto', 'novo pedido pos-fechado'),
]:
    resp = t(phone, text)
    print(f"  [label: {label}]")
    print(f"           entrada : {text}")
    print(f"           resposta: {resp[:120]}")
    print()
    time.sleep(0.5)

# G4: Situações críticas
print(f"\n{'='*60}")
print("  G4: SITUACOES CRITICAS")
print('='*60)
for phone, text, label in [
    ('T030', 'Desisti nao quero mais',    'PRODUCAO: desistencia'),
    ('T001', 'Voce e um robo ou humano?', 'pergunta se e bot'),
    ('T002', 'Faz por 10 reais',          'negociacao absurda de preco'),
    ('T003', '...',                        'mensagem vazia'),
    ('T004', 'Nao sei o que quero',        'indecisao total'),
    ('T005', 'Preciso de um logo animado para empresa de advocacia com cores pretas e douradas para usar nas redes sociais como marca dagua', 'mensagem longa e completa'),
]:
    resp = t(phone, text)
    print(f"  [label: {label}]")
    print(f"           entrada : {text}")
    print(f"           resposta: {resp[:130]}")
    print()
    time.sleep(0.5)
