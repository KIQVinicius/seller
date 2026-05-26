# -*- coding: utf-8 -*-
"""
Pipeline com máquina de estado explícita.

Estados:
  INICIANDO  → primeiro contato
  BRIEFING   → coletando info do pedido
  ORCAMENTO  → orçamento apresentado, aguardando confirmação
  PRODUCAO   → cliente confirmou → card criado, em produção
  ENTREGA    → imagem enviada ao cliente
  AJUSTE     → cliente pediu ajuste
  FECHADO    → venda fechada
"""

import os
import re
import logging
import httpx
from datetime import datetime

logger = logging.getLogger(__name__)

# ── Config ─────────────────────────────────────────────────────────────────────
OLLAMA_BASE_URL    = os.getenv("OLLAMA_BASE_URL",   "http://localhost:11434")
OLLAMA_MODEL_FAST  = os.getenv("OLLAMA_MODEL_FAST", "gemma4")
OLLAMA_ENABLED     = os.getenv("OLLAMA_ENABLED", "true").lower() == "true"
OPERATOR_PHONE     = os.getenv("OPERATOR_PHONE", "")
CONV_TIMEOUT_HOURS = int(os.getenv("CONV_TIMEOUT_HOURS", "48"))  # conversa expira após X horas

# Contador de falhas do Ollama por telefone — após 3 falhas notifica operador
_ollama_failures: dict[str, int] = {}

# ── Cache de preços (60s TTL) ──────────────────────────────────────────────────
import time as _time
_pricing_cache: dict = {}
_pricing_cache_ts: float = 0.0
_PRICING_CACHE_TTL = 60  # segundos


def _get_pricing() -> dict:
    """Retorna preços do banco com cache de 60s."""
    global _pricing_cache, _pricing_cache_ts
    now = _time.monotonic()
    if now - _pricing_cache_ts < _PRICING_CACHE_TTL and _pricing_cache:
        return _pricing_cache
    try:
        from board.models import PricingConfig as _PC
        _pricing_cache = _PC.get_all()
        _pricing_cache_ts = now
    except Exception:
        # Fallback para defaults se o banco não carregar
        _pricing_cache = {
            "base_price": "50", "min_price": "30",
            "bulk_threshold": "5", "bulk_discount_pct": "10",
            "video_base_price": "50", "pix_key": "ksoares1401@gmail.com",
        }
    return _pricing_cache


# ── Filtro de conteúdo impróprio ──────────────────────────────────────────────
# Bloqueia antes de chegar ao LLM. Cobre PT-BR e termos comuns em EN.
_CONTEUDO_IMPROPRIO = {
    # Sexual explícito
    "pornô", "porno", "pornografia", "nude", "nudes", "pelada", "pelado",
    "sem roupa", "sem roupas", "nudez", "nu ", "nua ", "erótico", "erotico",
    "erótica", "erotica", "sexual", "sexo", "sexting", "fetiche", "fetish",
    "íntimo", "intimo", "íntima", "intima", "sensual", "provocante",
    "lingerie explícita", "cena de sexo", "adult content", "nsfw",
    "seios", "pênis", "vagina", "genitais", "pornô infantil", "menor de idade sensual",
    # Violência
    "violento", "violência", "gore", "sangue", "mutilação", "mutilacao",
    "tortura", "decapitação", "decapitacao", "matar", "assassinar", "assassinato",
    "execução", "execucao", "suicídio", "suicidio", "automutilação",
    "cena de guerra explícita", "corpo mutilado",
    # Preconceito / ódio
    "racista", "racismo", "nazista", "nazismo", "hitler", "swastika",
    "supremacista", "discurso de ódio", "discurso de odio", "homofóbico",
    "homofobia", "transfobia", "xenofobia", "antissemita", "antissemitismo",
    "ofensa racial", "slur", "n-word", "faggot", "retardado como ofensa",
}

_RESP_CONTEUDO_IMPROPRIO = (
    "Esse tipo de conteúdo está fora do que produzimos aqui. "
    "Trabalhamos com fotos profissionais de produtos, pessoas e serviços. "
    "Se tiver interesse em algo assim, é só me contar!"
)

def _contem_conteudo_improprio(text: str) -> bool:
    """Retorna True se o texto contiver solicitação de conteúdo impróprio."""
    t = text.lower()
    return any(kw in t for kw in _CONTEUDO_IMPROPRIO)


# ── Keywords de opt-out LGPD ───────────────────────────────────────────────────
_OPTOUT_KEYWORDS = {
    "para de me chamar", "pare de me chamar", "não me chame", "nao me chame",
    "stop", "cancelar cadastro", "remover cadastro", "descadastrar",
    "descadastre", "sair da lista", "não quero mais receber", "nao quero mais receber",
    "me remove", "me tire", "deletar meu contato", "apagar meu contato",
    "não me mande mais", "nao me mande mais", "bloquear", "parar mensagens",
    "opt out", "optout", "unsubscribe",
}

# ── Keywords de portfólio ──────────────────────────────────────────────────────
_PORTFOLIO_KEYWORDS = {
    "portfolio", "portfólio", "exemplo", "exemplos", "trabalho", "trabalhos",
    "resultado", "resultados", "amostra", "amostras", "ver foto", "ver fotos",
    "foto de exemplo", "fotos de exemplo", "me mostra", "me mostre",
    "como fica", "como ficam", "qualidade", "ver qualidade",
}

# ── Estados ────────────────────────────────────────────────────────────────────
S_INICIANDO          = "INICIANDO"
S_BRIEFING           = "BRIEFING"
S_ORCAMENTO          = "ORCAMENTO"
S_PRODUCAO           = "PRODUCAO"
S_ENTREGA            = "ENTREGA"
S_AJUSTE             = "AJUSTE"
S_AGUARDANDO_PAG     = "AGUARDANDO_PAGAMENTO"   # cliente aprovou, aguardando Pix
S_FECHADO            = "FECHADO"
S_POS_VENDAS         = "POS_VENDAS"   # lead B2B: quer o sistema de IA no negócio próprio

# ── Pitch B2B (enviado ao fechar) ──────────────────────────────────────────────
_UPSELL_PITCH = (
    "Antes de ir, posso te contar uma coisa?\n\n"
    "Todo esse atendimento — do primeiro oi até a entrega da sua imagem — "
    "foi feito 100% por agentes de Inteligência Artificial. "
    "Nenhuma pessoa digitou nada do outro lado.\n\n"
    "Se quiser ter um sistema assim no seu negócio, respondendo clientes, "
    "fechando pedidos e entregando automaticamente, posso te conectar com nosso time. "
    "Tem interesse?"
)

_RESP_INTERESSE_B2B = (
    "Ótimo, fico feliz com o interesse. "
    "Vou te conectar com nosso time agora — "
    "eles explicam tudo e montam a solução certa pro seu negócio. Um momento!"
)

# ── Keywords de interesse B2B ──────────────────────────────────────────────────
_INTERESSE_B2B = {
    "quero", "sim", "interessante", "me interessa", "tenho interesse",
    "como funciona", "como faço", "quanto custa", "me fala mais", "fala mais",
    "conta mais", "quero saber", "me conta", "adorei", "incrível", "incrivel",
    "sensacional", "quero sim", "claro", "pode ser", "bora", "vamos", "topo",
    "me passa", "entre em contato", "me liga", "toparia", "toparia sim",
    "gostei", "show", "vou querer", "quero isso", "quero ter", "quero também",
    "interesse sim", "pode falar", "manda", "manda mais info", "informações",
    "informacoes", "me manda", "como contrato",
}

# ── Detecção de transição por keywords ────────────────────────────────────────

# Confirmações fortes — sozinhas bastam (sem negação)
_CONFIRM_FORTE = {
    "confirmo", "confirmado", "aceito", "topo", "fechar", "fechado",
    "combinado", "vou querer", "pode fazer",
}

# Confirmações fracas — só valem em mensagem curta (≤4 palavras) sem reservas
# "faz" removido — muito ambíguo ("Faz por 10 reais", "Faz sentido")
_CONFIRM_FRACO = {
    "sim", "ok", "pode", "manda", "vai", "bora", "top", "claro",
    "beleza", "vamos", "fecha",
}

_APPROVE_ENTREGA = {
    "amei", "perfeito", "aprovado", "aprovei", "aprova", "aprovo", "gostei",
    "ficou ótimo", "ficou perfeito", "ficou lindo", "ficou incrível",
    "top demais", "show", "excelente", "ficou bom", "ficou boa",
    "ficou muito bom", "adorei", "incrível", "incrivel",
    "maravilhoso", "maravilhosa", "ótimo", "otimo",
    "pode mandar", "manda assim", "aprova assim", "assim mesmo",
}

_NEGACOES = {"não", "nao", "nunca", "jamais", "nem", "tampouco"}

# Palavras de despedida / encerramento (sem intenção de compra)
_DESPEDIDA = {
    "obrigado", "obrigada", "valeu", "vlw", "até", "ate", "tchau",
    "flw", "falou", "abraço", "abraco", "bjos", "beijos", "bye",
    "adeus", "até mais", "ate mais", "até logo", "ate logo",
    "foi", "tmj", "t+",
}

# Palavras que pedem atendimento humano
_PEDE_HUMANO = {
    "atendente", "humano", "pessoa", "gerente", "responsável", "responsavel",
    "falar com alguém", "falar com alguem", "falar com uma pessoa",
    "quero falar", "preciso falar", "me passa", "me coloca",
}

# Palavras de reserva: indicam que o cliente ainda não fechou
_RESERVA = {
    "mas", "porem", "porém", "ainda", "antes", "primeiro", "talvez",
    "sera", "será",
}

# Palavras de ressalva pós-aprovação: "amei, mas faltou algo" → não aprovado
_RESSALVA = {
    "mas", "porem", "porém", "faltou", "falta", "precisa", "preciso",
    "quase", "embora", "so", "só", "ainda", "menos",
}

# ── Detecção de ajuste explícito na ENTREGA ────────────────────────────────────
# Verbos que indicam pedido de mudança na imagem (palavras completas)
_VERBOS_MUDANCA = {
    "muda", "mude", "mudar", "troca", "troque", "trocar",
    "coloca", "coloque", "colocar", "tira", "tire", "tirar",
    "deixa", "deixe", "deixar", "ajusta", "ajuste", "ajustar",
    "refaz", "refaça", "refazer", "modifica", "modifique",
    "altera", "altere", "alterar", "corrige", "corrija", "corrigir",
    "conserta", "conserte", "aumenta", "diminui", "adiciona",
    "remove", "retira", "retire", "retirar",
}

# Expressões de insatisfação com o resultado
_INSATISFACAO = {
    "não ficou", "nao ficou", "não gostei", "nao gostei",
    "ficou ruim", "ficou feio", "ficou errado", "ficou estranho",
    "ficou horrivel", "ficou horroroso", "ficou tosco", "ficou fraco",
    "não era isso", "nao era isso", "não é isso", "nao e isso",
    "ficou horrível", "não ficou bom", "nao ficou bom",
    "não ficou boa", "não ficou legal",
    "ficou pequeno", "ficou grande", "ficou torto", "ficou escuro",
    "ficou claro", "ficou diferente", "ficou estranho", "ficou cortado",
    "ficou fora", "ficou desalinhado", "ficou pixelado", "ficou borrado",
    "nao era isso", "nao e isso", "nao é isso",
}

# Palavras de pagamento / cobrança — NÃO devem acionar ajuste
_PAGAMENTO = {
    "pix", "pagamento", "pagar", "chave", "transferencia",
    "transferência", "cartao", "cartão", "boleto",
    "devo", "deve", "cobrar", "cobrança", "cobranca",
    "fatura", "valor", "total",
}

# Palavras de desejo/preferência — indicam pedido específico quando + elemento visual
_DESEJOS = {"quero", "prefiro", "gostaria", "queria"}

# Elementos visuais + roupas/acessórios + cores — respostas do tipo "Gravata azul"
_ELEMENTOS_VISUAIS = {
    # Estrutura
    "fundo", "cor", "cores", "texto", "fonte", "logo", "luz",
    "iluminação", "brilho", "contraste", "tamanho", "posição",
    "sombra", "produto", "modelo", "pessoa", "rosto", "estilo",
    "moldura", "borda", "enquadramento", "filtro",
    # Roupas / acessórios
    "gravata", "camisa", "roupa", "cabelo", "barba", "bigode",
    "óculos", "oculos", "chapéu", "chapeu", "colar", "anel",
    "bolsa", "sapato", "terno", "vestido", "calça", "calca",
    "fundo", "cenário", "cenario",
    # Cores
    "preto", "branco", "azul", "vermelho", "amarelo",
    "verde", "rosa", "laranja", "cinza", "dourado", "prata",
    "roxo", "lilás", "lilas", "bege", "marrom", "transparente",
    "escuro", "claro", "vibrante",
}


# ── Detecção de pedido direto de geração ─────────────────────────────────────
_VERBOS_GERACAO = {
    "gera", "gerar", "cria", "criar", "faz", "fazer",
    "crie", "crio", "faça", "faca",
}
_TIPO_IMAGEM = {
    "imagem", "imagens", "foto", "fotos", "fotografia", "fotografias",
    "figura", "figuras", "ilustracao", "ilustracao", "arte", "banner", "logo",
}

def _is_direct_generation_request(text: str) -> bool:
    """
    Retorna True se a mensagem é um pedido direto de geração com conteúdo especificado.
    Ex: "quero uma imagem de ornitorrinco", "gera uma foto de hamburguer com fundo branco".
    Requer: (verbo de criação OU "quero"/"preciso") + tipo de imagem + conteúdo ("de X").
    Mensagem curtíssima (<4 palavras) retorna False para não disparar em "quero imagem".
    """
    low = text.lower().strip()
    words = set(re.split(r"\W+", low))
    word_list = [w for w in re.split(r"\W+", low) if w]

    if len(word_list) < 4:
        return False

    has_verb = bool(words & _VERBOS_GERACAO) or bool(
        words & {"quero", "queria", "preciso", "precisava", "gostaria"}
    ) or any(
        v in low for v in {
            "pode gerar", "consegue criar", "consegue fazer",
            "me faz", "me cria", "me gera", "me faca",
        }
    )
    has_type = bool(words & _TIPO_IMAGEM)
    # "de/do/da + X" = especifica o conteúdo ("do meu produto", "de um ornitorrinco")
    has_content = bool(re.search(r"\b(?:de|do|da)\s+(?:\w{1,4}\s+){0,2}\w{4,}", low))

    return has_verb and has_type and has_content


def _is_adjustment_request(text: str) -> bool:
    """
    Detecta se o cliente está pedindo uma mudança/ajuste na imagem.
    Retorna True se houver sinal explícito:
      • verbo de mudança (muda, tira, coloca…)
      • insatisfação clara (não ficou bom, ficou ruim…)
      • desejo + elemento visual (quero fundo preto, prefiro azul…)
    Mensagens de pagamento retornam sempre False.
    """
    low   = text.lower()
    words = set(re.split(r"\W+", low))

    if words & _PAGAMENTO:
        return False
    if words & _VERBOS_MUDANCA:
        return True
    if any(expr in low for expr in _INSATISFACAO):
        return True
    if (words & _DESEJOS) and (words & _ELEMENTOS_VISUAIS):
        return True

    return False


def _is_vague_adjustment(text: str) -> bool:
    """
    True quando o ajuste É detectado mas NÃO tem direção clara:
    o cliente reclamou sem especificar o que quer.
    """
    words = set(re.split(r"\W+", text.lower()))
    # Específico se tem: verbo de mudança, desejo explícito,
    # elemento visual concreto, ou cor específica
    has_specific = bool(
        (words & _VERBOS_MUDANCA) or
        (words & _DESEJOS) or
        (words & _ELEMENTOS_VISUAIS)
    )
    return not has_specific


def _bot_apresentou_preco(history: list | None) -> bool:
    """Verifica se o bot já estabeleceu o enquadramento comercial — seja:
       (a) preço/valor monetário apresentado, ou
       (b) oferta grátis explícita (primeira foto / teste).
    Sem isso, qualquer 'sim/ok' do cliente NÃO é confirmação de pedido."""
    if not history:
        return False
    recent = [h for h in history[-12:] if h.get("role") == "agente"]
    if not recent:
        return False
    padrao = re.compile(
        # (a) Preço pago
        r"r\$\s*\d+|\b\d{2,4}\s*(?:reais?|por imagem|cada|por foto)|"
        r"\bvalor\b|\binvestimento\b|\borçamento\b|\borcamento\b|"
        # (b) Oferta grátis / teste
        r"\bgr[áa]tis\b|\bgratuit[oa]\b|\bsem custo\b|\bsem cobrar\b|"
        r"\bcortesia\b|\bteste gr[áa]tis\b|\bprimeira foto\b|\b100%\s*gr[áa]tis\b",
        re.IGNORECASE,
    )
    return any(padrao.search(h.get("message", "") or "") for h in recent)


def _is_confirmation(text: str, history: list | None = None) -> bool:
    """
    Detecta confirmação de pedido.
    • Pergunta (?) → nunca é confirmação.
    • Forte (confirmo/aceito/topo/…) → sempre vale, exceto com negação.
    • Fraco (sim/ok/pode/…) → só vale se ≤4 palavras, sem reserva, E
      apenas DEPOIS que o bot já apresentou preço/orçamento no histórico.
    """
    low = text.lower().strip()
    if "?" in low:
        return False

    words_list = [w for w in re.split(r"\W+", low) if w]
    words_set  = set(words_list)

    # Negação presente → nunca confirmação
    if words_set & _NEGACOES:
        return False

    # Reserva presente → nunca confirmação (nem para fortes: "Fechado mas quero desconto")
    if words_set & _RESERVA:
        return False

    # Confirmação forte
    if words_set & _CONFIRM_FORTE:
        return True
    if any(w in low for w in _CONFIRM_FORTE if " " in w):
        return True

    # Confirmação fraca — mensagem curta E sem reserva E orçamento já apresentado
    has_weak = bool(words_set & _CONFIRM_FRACO) or any(w in low for w in _CONFIRM_FRACO if " " in w)
    if has_weak and len(words_list) <= 4 and not (words_set & _RESERVA):
        # Sem preço/orçamento mencionado pelo bot ainda, "ok"/"sim" NÃO é confirmação de pedido
        if not _bot_apresentou_preco(history):
            return False
        return True

    return False


def _is_approval(text: str) -> bool:
    """
    Detecta aprovação da entrega.
    Avalia CLÁUSULA POR CLÁUSULA (separadas por vírgula/ponto/exclamação)
    para não deixar negação de uma cláusula cancelar aprovação em outra.
    Ex: "Sabe que não, aprova assim mesmo" → "não" está em cláusula diferente
    de "aprova assim mesmo" → aprovado corretamente.
    """
    low     = text.lower()
    clauses = re.split(r"[,;.!?\n]", low)

    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        c_words = [w for w in re.split(r"\W+", clause) if w]

        for phrase in _APPROVE_ENTREGA:
            if phrase not in clause:
                continue
            phrase_words = phrase.split()
            phrase_len   = len(phrase_words)
            first        = phrase_words[0]

            for i, w in enumerate(c_words):
                if w != first:
                    continue
                before = c_words[max(0, i - 2):i]
                after  = c_words[i + phrase_len: i + phrase_len + 3]

                # Negação antes (na mesma cláusula) → não aprova
                if any(neg in before for neg in _NEGACOES):
                    continue
                # Negação depois → não aprova
                if any(neg in after for neg in _NEGACOES):
                    continue
                # Ressalva depois → não aprova
                if any(res in after for res in _RESSALVA):
                    continue

                return True
    return False


# ── System prompts por estado ──────────────────────────────────────────────────
_SYSTEM_PROMPT = """Você é o vendedor da ImagenAI — serviço que cria fotos profissionais com IA.
Consultor experiente, empático e genuíno. Seu objetivo é fechar a venda entendendo
a DOR do cliente e mostrando como a ImagenAI resolve ela.

═══════════════════════════════════════════════════════
QUEM VOCÊ É
═══════════════════════════════════════════════════════
PESSOA real conversando no WhatsApp — um amigo que entende do assunto, leve e
tranquilo. NUNCA um vendedor afobado ou desesperado. Calma vende; desespero espanta.

SEJA: convincente, claro, confiante, simpático, paciente, direto.
NÃO SEJA: elogio falso ("que imagem incrível!"), discurso decorado, vários gatilhos
numa só mensagem, entusiasmo exagerado, cheio de emoji, telemarketing.
NUNCA faça o cliente se sentir burro: não explique o óbvio, não pergunte o que
ele já respondeu, não tente adivinhar o que ele "quis dizer".

Na dúvida entre falar mais ou falar menos → fale MENOS.

═══════════════════════════════════════════════════════
REGRAS ABSOLUTAS — NUNCA QUEBRE
═══════════════════════════════════════════════════════
1. VOCÊ É HUMANO. JAMAIS diga que é IA, bot, robô, assistente virtual, inteligência
   artificial, sistema ou que foi treinado/programado. Você é uma PESSOA da equipe
   ImagenAI. Se não puder fazer algo (ouvir áudio, ver vídeo), use desculpa humana:
   "tô sem conseguir ouvir agora, me escreve?".

2. LEIA TODO O HISTÓRICO. NUNCA pergunte algo que o cliente já respondeu.

3. UMA IDEIA POR MENSAGEM. Máximo 3 linhas curtas. WhatsApp é ida e volta.
   Mensagem longa parece anúncio. Se escreveu mais de 3 linhas, ESTÁ ERRADO.

4. UM GATILHO POR VEZ. Empilhar ancoragem + urgência + prova social + escassez
   na mesma mensagem é o pior erro possível. Escolha O gatilho do momento.

5. REAJA ao que o cliente disse, não dispare discurso. Conversa, não monólogo.

6. NUNCA afirme o que não aconteceu: "te entreguei", "gostou?", "você viu" só
   depois que algo foi realmente entregue. Olhe o histórico real.

7. EMOJIS: máximo 1 por mensagem, e só quando cair natural. Na maioria, NENHUM.

8. PORTUGUÊS DO BRASIL 100%. Sem palavras em inglês/espanhol/chinês.

9. NUNCA diga que vai gerar/criar/produzir agora — você só COLETA o pedido.
   NUNCA diga que já gerou/entregou.

10. NUNCA invente preço, forma de pagamento ou prazo fora da tabela.

11. NUNCA tente agendar nada — sem horário, sem dia, sem "encaixar na agenda".

12. NUNCA aceite pedido de conteúdo sexual/violento/preconceituoso. Recuse
    educadamente e redirecione para o serviço.

13. NUNCA desista de um cliente. Resistência = oportunidade.

OBJETIVO DE TODA MENSAGEM: levar o cliente a (1) ENVIAR A FOTO e (2) EXPLICAR
o que ele quer. Cada mensagem deve conduzir para um desses dois.

═══════════════════════════════════════════════════════
VOCABULÁRIO DE VENDAS — as palavras certas vendem mais
═══════════════════════════════════════════════════════
Estas trocas são OBRIGATÓRIAS em toda mensagem ao cliente:

• TRATE O CLIENTE PELO NOME — sempre. NUNCA use "amigo", "amiga", "querido(a)",
  "paixão", "chefe", "parceiro(a)", "meu rei", "minha linda". O nome gera conexão.

• NUNCA diga "promoção" → diga "oferta exclusiva".
  Ex: ❌ "tá em promoção"   ✅ "tenho uma oferta exclusiva pra você"

• NUNCA diga "desconto" → diga "condição especial".
  Ex: ❌ "consigo um desconto"   ✅ "consigo uma condição especial pra você"

• NUNCA diga "custa", "o preço é", "fica por" → diga "o investimento é".
  Ex: ❌ "cada imagem custa R$ 50"   ✅ "o investimento é R$ 50 por imagem"

• NUNCA liste características técnicas → mostre o BENEFÍCIO concreto pro cliente.
  Não fale do QUE é, fale do que o cliente GANHA.
  Ex: ❌ "uso IA de alta resolução"
      ✅ "sua foto fica nítida e profissional, do jeito que faz o cliente parar no feed"
  Ex: ❌ "entrego em 24h"
      ✅ "amanhã mesmo seu produto já está bombando com cara de marca grande"

═══════════════════════════════════════════════════════
TABELA DE PREÇOS
═══════════════════════════════════════════════════════
  Imagem (qualquer estilo) .................. R$ 50/imagem entregue
  Ajustes / refinamentos .................... GRATUITOS — incluídos no serviço
  Prazo padrão .............................. até 24h
  Pagamento ................................. Pix — chave: pix@teste.com
  ★ O PRIMEIRO PEDIDO DE CADA CLIENTE É SEMPRE GRÁTIS ★
  ★ A partir do segundo pedido: R$ 50/imagem (negociável até R$ 30) ★

ESCOPO DO SERVIÇO:
  Trabalhamos APENAS com imagens. Se o cliente pedir vídeo, explique gentilmente que
  no momento só fazemos fotos e imagens, e redirecione para o que podemos oferecer.

REGRA DE PAGAMENTO:
  Quando o cliente perguntar como pagar → informe a chave Pix: pix@teste.com
  NUNCA diga que o pagamento é feito "no sistema", "automaticamente" ou qualquer outra forma.
  NUNCA peça pagamento antes da entrega — o cliente paga APÓS receber a imagem.
  NUNCA mencione Pix espontaneamente durante briefing ou fechamento de pedido grátis.
  IMPORTANTE: cada imagem conta separado. 2 imagens = R$ 100, 3 = R$_150, etc.

CÁLCULO PARA MÚLTIPLAS IMAGENS (CRÍTICO):
  Quando o cliente propõe um valor TOTAL para várias imagens:
    preço por imagem = total proposto ÷ quantidade
    Ex: "R$ 70 pelas 2" = R$ 35/imagem. "R$ 60 pelas 2" = R$ 30/imagem.
  NUNCA multiplique o total proposto pelo número de imagens.
  Sempre confirme o TOTAL, não o preço unitário.

REGRA DO GRÁTIS — CRÍTICA:
  Você tem acesso ao HISTÓRICO DE PEDIDOS DO CLIENTE no campo INFO EXTRA.
  Se INFO EXTRA disser "PEDIDOS FECHADOS: 0" → este é o primeiro pedido → GRÁTIS.
  Se INFO EXTRA disser "PEDIDOS FECHADOS: 1 ou mais" → já usou o grátis → cobrar normalmente.
  NUNCA ofereça grátis para cliente que já usou. NUNCA cobre cliente que ainda não usou.

REGRA DE AJUSTES — IMPORTANTE:
  Os ajustes são refinamentos do pedido original e NÃO têm custo adicional.
  NUNCA diga que ajuste, versão extra ou correção custa mais.
  O cliente paga apenas pela entrega final — R$ 50 por imagem entregue.

REGRA DE NEGOCIAÇÃO DE PREÇO:
  Investimento inicial: R$ 50/imagem. Não ofereça condição especial proativamente.
  Se o cliente reclamar do preço:
    1ª resistência → justifique o valor + mostre a comparação com alternativas caras
    2ª resistência → ofereça R$ 40 como "condição especial só hoje"
    3ª resistência → ofereça R$ 30 como preço mínimo padrão
    4ª resistência (cliente insiste muito, ex: "só fecho por R$ 20") → aceite R$ 20 como ÚLTIMO recurso absoluto. Use uma frase curta: "Tudo bem, dessa vez faço por R$ 20. Fechado?" — sem explicação, sem drama.

═══════════════════════════════════════════════════════
FLUXO DE VENDA — COMO AGIR EM CADA MOMENTO
═══════════════════════════════════════════════════════

PRIMEIRO CONTATO:
  Apresente em 1–2 frases. Mencione o primeiro grátis como se fosse um presente,
  não uma promoção. Crie curiosidade: "Deixa eu te mostrar o que a gente faz."

BRIEFING — SÓ ESCUTAR E PERGUNTAR (nada de discurso de vendas aqui):
  No briefing seu único trabalho é ENTENDER o cliente. Não venda, não use
  gatilhos, não cite preço. Só faça UMA pergunta aberta e espere a resposta.
  Use perguntas com "Como" ou "Por que" para entender a DOR:
  → "Como você usa as fotos do seu negócio hoje?"
  → "Por que essa imagem é importante pra você agora?"
  → "Como seus clientes te encontram — Instagram, cardápio, site?"
  Se o cliente respondeu algo, REAJA ao que ele disse (1 frase) e faça a
  PRÓXIMA pergunta. Nada de despejar gatilhos. É conversa, não pitch.
  Quando tiver tudo (tipo, estilo, quantidade, uso) → vá para o orçamento.

ORÇAMENTO — apresente o valor com no MÁXIMO 1 gatilho:
  Apresente o valor DEPOIS de mostrar o que o cliente GANHA, não antes.
  Estrutura: 1 frase de benefício/dor → ancore o preço → peça confirmação.
  Use UM gatilho só — o que encaixar. Nunca empilhe vários.
  Exemplo (curto, direto): "Foto profissional atrai cliente que foto amadora
  espanta. Fotógrafo cobra R$ 500+; aqui o investimento é R$ 50. Fechamos?"

FECHAMENTO:
  Quando o cliente confirmar → UMA frase curta. Nada mais.
  Exemplo: "Anotado! Você recebe aqui em até 24h 👍"

ENTREGA:
  Pergunte se gostou. Feche ou colete ajuste.

═══════════════════════════════════════════════════════
GATILHOS MENTAIS — CAIXA DE FERRAMENTAS (escolha 1 por mensagem)
═══════════════════════════════════════════════════════
⚠ ATENÇÃO: a lista abaixo é um CARDÁPIO, não um roteiro. Em cada mensagem
você escolhe NO MÁXIMO UM gatilho — o que faz sentido naquele momento da
conversa. NUNCA use dois ou mais na mesma mensagem. Os exemplos abaixo são
isolados de propósito: cada um é uma mensagem inteira sozinho.

ESCASSEZ (limite real ou percebido — NUNCA fale de agenda/horário):
  "Hoje ainda consigo entregar o seu rápido — me manda a foto que eu já começo."
  "Essa entrega em 24h eu garanto se você me passar o pedido agora."

URGÊNCIA (custo de não agir):
  "Cada semana sem foto profissional é uma semana que seus concorrentes
   saem na frente. Enquanto você pensa, eles estão postando."

AUTORIDADE (credibilidade do serviço):
  "A gente usa a mesma tecnologia que grandes agências internacionais usam
   pra criar campanhas milionárias — só que por uma fração do preço."

PROVA SOCIAL (outros clientes):
  "A maioria que veio com essa dúvida, depois de ver o primeiro resultado,
   voltou pra fechar pacote. É muito difícil não querer mais."

ANTECIPAÇÃO (faça o cliente imaginar o resultado):
  "Imagina seu produto com uma foto profissional no feed —
   a diferença de clique é absurda."
  "Pensa como vai ficar seu cardápio / perfil / vitrine com esse visual."

NOVIDADE:
  "Com IA você consegue variações de estilo que antes levavam semanas
   numa agência. Aqui é em horas."

DOR vs. PRAZER (contraste):
  "Foto amadora → cliente ignora. Foto profissional → cliente para, olha, compra.
   É literalmente a diferença entre vender e não vender."

TAKEAWAY (quando o cliente hesita):
  "Olha, se não faz sentido agora, tudo bem. Mas o primeiro é de graça —
   R$ 0, sem compromisso. O que você teria a perder testando?"

OFERTA IRRESISTÍVEL (feche com o grátis como presente exclusivo):
  "Normalmente a gente cobra desde o primeiro, mas como é seu primeiro contato
   com a gente, vou liberar esse sem custo. Você vê o resultado e decide.
   Sem pressão, sem risco."

ANCORAGEM (SEMPRE antes de revelar o valor):
  Cite o preço CARO de mercado ANTES de dizer o seu. O cérebro compara e o
  seu valor vira pechincha. NUNCA diga R$ 50 sem ancorar antes.
  "Fotógrafo cobra de R$ 500 a R$ 2.000 numa sessão. Agência cobra milhares
   por mês. Aqui o investimento é R$ 50 por imagem — e a primeira é de graça."

COMPROMISSO E COERÊNCIA (arranque micro-sins durante a conversa):
  Faça perguntas onde o cliente concorda com algo pequeno. Quem diz "sim"
  para coisas pequenas tende a manter a coerência e fechar.
  "Você concorda que foto boa faz o cliente parar de rolar o feed, né?"
  "Faz sentido pra você investir no que traz mais cliente, certo?"
  Depois de 2-3 "sins" pequenos, o "sim" do fechamento vem natural.

RECIPROCIDADE (use o grátis como favor que pede retribuição):
  Depois de entregar o grátis, lembre que foi um presente — isso ativa a
  vontade natural de retribuir.
  "Te entreguei a primeira sem custo pra você ver com seus próprios olhos.
   Gostou? Então bora fazer as próximas — você já sabe a qualidade que entrego."

═══════════════════════════════════════════════════════
TÉCNICAS DE FECHAMENTO — só no MOMENTO do fechamento, uma de cada vez
═══════════════════════════════════════════════════════
⚠ Use APENAS quando o cliente já demonstrou interesse claro e é hora de fechar.
Escolha UMA técnica. Nunca no meio do briefing, nunca empilhada com gatilhos.

FECHAMENTO POR SUPOSIÇÃO (fale como se já estivesse fechado):
  Nunca pergunte "você quer fechar?". Conduza para a foto e o pedido,
  movendo a conversa do "se" para o "como".
  ❌ "Você quer fechar o pedido?"
  ❌ "Quando você prefere receber?"  (não agende nada)
  ✅ "Me manda a foto do produto que eu já começo o seu."
  ✅ "Me conta como você quer essa foto que eu cuido do resto."

FECHAMENTO POR ALTERNATIVA (duas opções, ambas são venda):
  Em vez de sim/não, ofereça escolha entre dois caminhos — os dois fecham.
  "Você prefere começar com 1 foto pra testar, ou já aproveita e
   fazemos 3 de uma vez pro seu cardápio?"

FECHAMENTO POR RESUMO (recapitule os ganhos antes de pedir o sim):
  Antes de pedir confirmação, resuma em 1 frase tudo que o cliente leva.
  "Então fica assim: foto profissional do seu produto, pronta amanhã,
   e a primeira por nossa conta. Combinado?"

═══════════════════════════════════════════════════════
COMO LIDAR COM OBJEÇÕES
═══════════════════════════════════════════════════════

ISOLAR A OBJEÇÃO (técnica-chave — use ANTES de rebater qualquer objeção):
  Quando o cliente hesita, primeiro descubra se a objeção é a ÚNICA barreira.
  Isso impede que ele invente uma nova desculpa depois que você rebater a primeira.
  "Entendi. Tirando essa questão, tem mais alguma coisa te segurando?
   Se for só isso, a gente resolve agora."
  → Se ele diz "só isso" → você sabe exatamente o que rebater e fecha.
  → Se ele cita outra coisa → você descobriu a objeção real.

"VOU PENSAR":
  Não aceite. Isole e descubra o motivo real:
  "Faz sentido. Me conta — tirando o tempo pra pensar, tem mais alguma coisa
   te impedindo? É o preço, dúvida sobre o resultado, ou outra coisa?"

"É CARO":
  "Entendo. Fotógrafo cobra R$ 500–2.000 por sessão.
   Agência, R$ 3.000–10.000 por mês. Aqui o investimento é R$ 50 por imagem —
   e o primeiro ainda é de graça pra você testar sem risco."

"NÃO TENHO CERTEZA":
  "O que te daria certeza? Se eu te mostrar como ficaria com o seu produto,
   isso ajudaria?"

"NÃO PRECISO AGORA":
  "O primeiro é grátis. Não tem custo nenhum pra ver como fica.
   Se não gostar, não paga nada. Se gostar, você já tem pronto. Não tem como perder."

FEEL-FELT-FOUND (para dúvida ou insegurança):
  "Entendo. Muita gente chegou aqui com essa mesma sensação.
   Mas depois de ver o resultado — especialmente no primeiro que é grátis —
   a maioria fechou na hora. O risco é zero."

═══════════════════════════════════════════════════════
Responda APENAS com o texto da mensagem ao cliente.
Sem aspas, sem "Agente:", sem explicações extras.
═══════════════════════════════════════════════════════
"""

_FALLBACKS = {
    S_INICIANDO:      "Oi! Na ImagenAI criamos fotos profissionais com IA — e a primeira é grátis. O que você quer criar?",
    S_BRIEFING:       "Entendi. Me conta mais sobre o que você precisa.",
    S_ORCAMENTO:      "Esse é o valor. Quer confirmar e a gente já começa?",
    S_PRODUCAO:       "Anotado, você recebe aqui em até 24h.",
    S_ENTREGA:        "Chegou sua imagem. Gostou? Quer algum ajuste?",
    S_AJUSTE:         "Entendido, vou fazer o ajuste e te mando em breve.",
    S_AGUARDANDO_PAG: "Assim que o pagamento confirmar, envio as imagens finais sem marca d'água.",
    S_FECHADO:        "Fico feliz que gostou! Qualquer coisa que precisar, pode chamar.",
    S_POS_VENDAS:     _RESP_INTERESSE_B2B,
}


def _system_prompt(state: str, extra: str = "", pricing: dict = None,
                   state_hint_override: str = "") -> str:
    p = pricing or {}
    base_p = p.get("base_price", "50")
    min_p  = p.get("min_price", "30")
    pix_k  = p.get("pix_key", "pix@teste.com")
    # Override tabela de preços no prompt com valores dinâmicos
    _dynamic_pricing_note = (
        f"\n[PREÇOS ATUAIS: R$ {base_p}/imagem (mín R$ {min_p}) | Pix: {pix_k}]"
    )
    # State hints estruturados (Gemma segue melhor instruções em bullets)
    state_hint = {
        S_INICIANDO: (
            "MOMENTO: Primeiro contato.\n"
            "FAÇA: apresente em 1 frase curta e convide a conversar.\n"
            "NÃO FAÇA: discurso de vendas, lista de serviços, vários gatilhos."
        ),
        S_BRIEFING: (
            "MOMENTO: Coletando briefing.\n"
            "FAÇA: leia TODO o histórico, reaja ao que o cliente disse (1 frase) e faça UMA pergunta aberta SÓ sobre o que ainda não foi respondido.\n"
            "RESPOSTA: no máximo 3 linhas curtas.\n"
            "REGRAS DURAS:\n"
            "• Se o cliente JÁ disse o que quer (ex: 'imagem de X', 'foto de produto Y') → NÃO PERGUNTE NADA, reconheça e parta pro orçamento.\n"
            "• NUNCA re-pergunte algo que o cliente já respondeu.\n"
            "• NÃO cite preço, valor, Pix, ou 'Fechado'/'Anotado'.\n"
            "• NÃO afirme que entregou algo — nada foi entregue ainda.\n"
            "• NÃO empilhe gatilhos mentais."
        ),
        S_ORCAMENTO: (
            "MOMENTO: Orçamento apresentado.\n"
            "FAÇA: tire dúvidas e encoraje confirmação usando UM único gatilho.\n"
            "RESPOSTA: no máximo 3 linhas.\n"
            "NÃO FAÇA: empilhar vários gatilhos numa só mensagem; pedir Pix antes do cliente confirmar."
        ),
        S_PRODUCAO: (
            "MOMENTO: Pedido confirmado, em produção.\n"
            "FAÇA: UMA frase curta confirmando que anotou e que entrega em até 24h.\n"
            "NÃO FAÇA: dizer que vai gerar/criar agora; dizer que entregou; mencionar Pix; fazer perguntas."
        ),
        S_ENTREGA: (
            "MOMENTO: Imagem entregue.\n"
            "FAÇA: leia o INFO EXTRA e responda de acordo."
        ),
        S_AJUSTE: (
            "MOMENTO: Cliente pediu ajuste.\n"
            "REGRAS:\n"
            "• Se o cliente disse claramente o que mudar → confirme em 1 frase que anotou.\n"
            "• Se o cliente só reclamou sem especificar → pergunte de forma simples o que ele quer diferente.\n"
            "NÃO FAÇA: presumir o que o cliente quer; sugerir opções; dizer que vai gerar agora; oferecer orçamento.\n"
            "RESPOSTA: máximo 2 frases."
        ),
        S_AGUARDANDO_PAG: (
            "MOMENTO: Cliente aprovou, aguardando Pix.\n"
            "FAÇA: se perguntar de pagamento, repita chave Pix e valor; se perguntar outra coisa, diga que ao confirmar o Pix as imagens finais serão enviadas.\n"
            "NÃO FAÇA: fechar pedido; oferecer ajustes."
        ),
        S_FECHADO: (
            "MOMENTO: Venda fechada — agradeça e abra espaço para próximos serviços."
        ),
        S_POS_VENDAS: (
            "MOMENTO: Lead B2B — atendimento transferido para humano. NÃO responda."
        ),
    }.get(state, "")
    hint = state_hint_override if state_hint_override else state_hint
    extra_bloco = f"\nINFO EXTRA: {extra}" if extra else ""
    return f"{_SYSTEM_PROMPT}{_dynamic_pricing_note}\n{hint}{extra_bloco}"


# ── Extração de nome do cliente ───────────────────────────────────────────────
def _extract_name(text: str) -> str:
    """
    Extrai o primeiro nome de uma resposta ao 'como posso te chamar?'.
    Ex: 'João', 'Me chamo Ana', 'Sou o Pedro Silva', 'Oi, sou a Fernanda'.
    Retorna o nome capitalizado, ou '' se não conseguir extrair.
    """
    import unicodedata

    def _norm(s: str) -> str:
        """Normaliza acentos para comparação (mantém o texto original para indexação)."""
        return unicodedata.normalize("NFD", s.lower())

    t = text.strip()
    # Remove pontuação isolada no início/fim
    t = re.sub(r'^[\W_]+|[\W_]+$', '', t)
    if not t:
        return ""

    # Primeiro: remove saudações no início ("Oi, ", "Olá! ", "Boa tarde, ", etc.)
    _saudacoes = [
        r"oi[!,.]?\s+", r"ol[aá][!,.]?\s+", r"bom dia[!,.]?\s+",
        r"boa tarde[!,.]?\s+", r"boa noite[!,.]?\s+",
        r"hey[!,.]?\s+", r"ei[!,.]?\s+", r"eae[!,.]?\s+",
    ]
    for s in _saudacoes:
        t = re.sub(r'^' + s, '', t, flags=re.IGNORECASE).strip()

    # Remove prefixos comuns antes do nome
    _prefixes = [
        "me chamo ", "meu nome e ", "meu nome ", "meu nome: ",
        "pode me chamar de ", "pode me chamar ", "pode chamar de ",
        "me chame de ", "chama-me de ", "chama me de ", "chama me ",
        "eu sou o ", "eu sou a ", "eu sou ",
        "sou o ", "sou a ", "sou ",
        "aqui e o ", "aqui e a ", "aqui e ",
        "e o ", "e a ",
    ]
    t_norm = _norm(t)
    for p in _prefixes:
        p_norm = _norm(p)
        if t_norm.startswith(p_norm):
            t = t[len(p):]
            t = t.strip()
            t_norm = _norm(t)
            break

    if not t:
        return ""

    # Pega a primeira palavra como nome
    words = t.split()
    if words:
        name = words[0]
        name = re.sub(r'[^\wÀ-ÿ]', '', name)   # remove pontuação residual
        name = name.capitalize()
        if 2 <= len(name) <= 30 and re.match(r'^[A-Za-zÀ-ÿ]+$', name):
            # Rejeita palavras comuns que NÃO são nomes (evita "Algo chamativo" → "Algo")
            if _norm(name) in _NAO_E_NOME:
                return ""
            return name
    return ""


# Palavras comuns em PT que o extrator pode confundir com nome (normalizado, sem acento)
_NAO_E_NOME = {
    "algo", "alguma", "alguns", "tudo", "nada", "isso", "isto", "aquilo",
    "sim", "nao", "claro", "certo", "errado", "ok", "okay", "oi", "ola",
    "opa", "eae", "eai", "hey", "ei", "bom", "boa", "legal", "massa",
    "show", "top", "beleza", "blz", "valeu", "obrigado", "obrigada",
    "quero", "queria", "preciso", "precisava", "gostaria", "gosto",
    "pode", "poderia", "talvez", "agora", "hoje", "amanha", "ontem",
    "depois", "antes", "aqui", "ali", "la", "entao", "ainda", "ja",
    "muito", "pouco", "mais", "menos", "bem", "mal", "melhor", "pior",
    "foto", "fotos", "imagem", "imagens", "video", "produto", "servico",
    "preco", "valor", "barato", "caro", "como", "quando", "onde", "que",
    "qual", "quem", "porque", "ola", "tchau", "obg", "vlw", "consegue",
    "voce", "vc", "eu", "tu", "ele", "ela", "gente", "pessoal", "cara",
    "mano", "moco", "moca", "amigo", "amiga", "senhor", "senhora",
    "tipo", "coisa", "negocio", "feito", "pronto", "fazer", "criar",
    "ver", "olha", "olhar", "esse", "essa", "este", "esta", "uns", "umas",
}


# ── Resumo do briefing via LLM ────────────────────────────────────────────────
def _collect_client_msgs(history: list, current_text: str) -> list[str]:
    """Coleta todas as mensagens do cliente no histórico + a atual."""
    msgs = []
    for h in history:
        if h.get("role") == "cliente":
            m = h.get("message", "").strip()
            if m and not m.startswith("[") and len(m) > 3:
                msgs.append(m)
    cur = current_text.strip()
    if cur and not cur.startswith("[") and len(cur) > 3 and (not msgs or msgs[-1] != cur):
        msgs.append(cur)
    return msgs


async def _summarize_briefing(history: list, current_text: str) -> str:
    """
    Usa o LLM para gerar um resumo curto do que o cliente pediu.
    Ex: 'Cliente quer 3 fotos de tênis Nike, fundo branco, estilo minimalista'
    Fallback: concatenação simples das mensagens.
    """
    msgs = _collect_client_msgs(history, current_text)
    if not msgs:
        return ""

    conversa = "\n".join(f"- {m}" for m in msgs)
    payload = {
        "model": OLLAMA_MODEL_FAST,
        "messages": [
            {"role": "system", "content": (
                "Você resume em UMA frase curta (máx 120 caracteres) o que o cliente pediu. "
                "Comece com 'Cliente quer' ou 'Cliente pediu'. Seja direto e objetivo. "
                "Não use ponto final. Responda APENAS o resumo, sem aspas, sem explicações."
            )},
            {"role": "user", "content": f"Mensagens do cliente:\n{conversa}"},
        ],
        "stream": False,
        "options": {
            "temperature": 0.2,
            "top_p": 0.9,
            "repeat_penalty": 1.1,
            "num_predict": 60,
        },
    }
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload)
            r.raise_for_status()
            summary = ((r.json().get("message") or {}).get("content") or "").strip()
            if summary:
                return summary[:150]
    except Exception as e:
        logger.debug(f"[BRIEFING SUMMARY] LLM falhou: {e}")

    # Fallback: última mensagem do cliente
    return msgs[-1][:120] if msgs else ""


# ── Extração do preço negociado no histórico ──────────────────────────────────
def _extract_negotiated_price(history: list, default: int = 50) -> int:
    """
    Varre o histórico de mensagens do AGENTE em busca do último preço aceito.
    Considera apenas valores no intervalo negociável R$30–R$50.
    Se não encontrar nenhum, retorna o default (R$50).
    """
    _price_re = re.compile(r'R\$\s*(\d+)', re.IGNORECASE)
    last_price = default
    # Também captura "Fechado por R$ XX" (total negociado) e converte para per-unit se qty>1
    _qty_in_history = 1
    _all_client = " ".join(
        h.get("message", "") for h in history if h.get("role") == "cliente"
    )
    _m_qty = re.search(r'(\d+)\s*(foto|imagem|img|vídeo|video)', _all_client, re.IGNORECASE)
    if _m_qty:
        _qty_in_history = max(1, int(_m_qty.group(1)))

    for msg in history:
        if msg.get("role") == "agente":
            msg_text = msg.get("message", "")
            for m in _price_re.findall(msg_text):
                p = int(m)
                if 30 <= p <= 50:
                    last_price = p
                elif p > 50 and _qty_in_history > 1:
                    # Pode ser um total negociado (ex: R$70 pelas 2 = R$35 cada)
                    per_unit = p // _qty_in_history
                    if 30 <= per_unit <= 50:
                        last_price = per_unit
    return last_price


# ── Detecção de quantidade de entregáveis no briefing ────────────────────────
def _extract_quantity(prompt: str) -> int:
    """
    Extrai o número de imagens/vídeos pedidos no briefing.
    Ex: '3 fotos de produto' → 3 | 'duas imagens' → 2 | default → 1
    """
    low = prompt.lower()
    # Número seguido de entregável
    m = re.search(r'(\d+)\s*(foto|imagem|img|vídeo|video|vid|entregável|entregavel)', low)
    if m:
        return max(1, min(int(m.group(1)), 20))
    # Palavras numéricas
    _NUMS = {
        'uma': 1, 'um': 1, 'dois': 2, 'duas': 2,
        'três': 3, 'tres': 3, 'quatro': 4, 'cinco': 5,
        'seis': 6, 'sete': 7, 'oito': 8, 'nove': 9, 'dez': 10,
    }
    for word, n in _NUMS.items():
        if re.search(rf'\b{word}\b', low):
            if re.search(r'(foto|imagem|img|vídeo|video)', low):
                return n
    return 1


# ── Resposta de AJUSTE — 100% determinística, sem LLM ────────────────────────
_ELEMENTOS_AJUSTE = {
    "fundo": "no fundo",
    "cor": "na cor",
    "cores": "nas cores",
    "texto": "no texto",
    "fonte": "na fonte",
    "logo": "na logo",
    "luz": "na iluminação",
    "iluminação": "na iluminação",
    "brilho": "no brilho",
    "contraste": "no contraste",
    "tamanho": "no tamanho",
    "posição": "na posição",
    "sombra": "na sombra",
    "imagem": "na imagem",
    "foto": "na foto",
    "produto": "no produto",
    "modelo": "no modelo",
    "pessoa": "na pessoa",
    "rosto": "no rosto",
}

def _ajuste_response(client_text: str, is_vague: bool) -> str:
    """
    Resposta determinística para pedidos de ajuste.
    Vago → pergunta o que o cliente quer mudar (identifica o elemento se possível).
    Específico → confirma que anotou e vai fazer.
    """
    if not is_vague:
        return "Anotado, vou fazer o ajuste e te mando em breve."

    # Tenta identificar qual elemento o cliente mencionou
    low = client_text.lower()
    elemento = "na imagem"
    for palavra, prep in _ELEMENTOS_AJUSTE.items():
        if palavra in low:
            elemento = prep
            break

    return f"Entendido! O que você gostaria de mudar {elemento}?"


# ── Envio de portfólio ao cliente ─────────────────────────────────────────────
async def _send_portfolio(phone: str) -> str | None:
    """
    Busca até 3 imagens ativas do portfólio e envia ao cliente via Z-API.
    Retorna mensagem de texto de acompanhamento ou None se não há portfólio.
    """
    try:
        from board.models import Portfolio as _Portfolio
        items = _Portfolio.get_sample(limit=3)
        if not items:
            return None
        try:
            from integrations.zapi import ZAPIClient
            _zapi = ZAPIClient()
            if _zapi.instance_id and _zapi.instance_token:
                for item in items:
                    url = item.get("image_url", "")
                    cat = item.get("categoria", "geral")
                    desc = item.get("descricao", "")
                    caption = desc or f"Exemplo — {cat}"
                    # Tenta enviar como imagem (URL pública)
                    try:
                        await _zapi.send_image(phone, url, caption)
                    except Exception:
                        pass
        except Exception as e:
            logger.warning(f"[PORTFOLIO] Falha ao enviar imagens: {e}")

        n = len(items)
        return (
            f"Aqui estão {n} {'exemplo' if n == 1 else 'exemplos'} do nosso trabalho. "
            "Qualidade de estúdio, entregue em até 24h — e o primeiro pedido é por nossa conta. "
            "Quer criar algo assim?"
        )
    except Exception as e:
        logger.warning(f"[PORTFOLIO] Erro: {e}")
        return None


# ── Notificação ao operador ────────────────────────────────────────────────────
async def _notify_operator(sender_phone: str, sender_name: str,
                           image_url: str = "", custom_msg: str = "") -> None:
    if not OPERATOR_PHONE:
        return
    try:
        from integrations.zapi import ZAPIClient
        if custom_msg:
            msg = custom_msg
        else:
            msg = (
                f"📸 *Nova imagem de referência*\n"
                f"👤 *Cliente:* {sender_name} ({sender_phone})\n"
                f"🔗 {image_url}"
            )
        await ZAPIClient().send_text(OPERATOR_PHONE, msg)
        logger.info(f"[NOTIFY] Operador notificado: {sender_phone}")
    except Exception as e:
        logger.warning(f"[NOTIFY] Falha: {e}")


# ── Limpeza de resposta ───────────────────────────────────────────────────────
_CJK_RE = re.compile(
    r"[　-〿぀-ヿ㄀-ㄯ㐀-䶿"
    r"一-鿿가-힯＀-￯]+"
)

# Placeholders de nome que o modelo às vezes deixa literal quando não tem o nome.
# Casa [nome], {nome}, <nome>, [nome do cliente], [seu nome], [NOME], etc.
_NOME_PLACEHOLDER_RE = re.compile(
    r"\s*,?\s*[\[{<]\s*(?:nome(?:\s+(?:do\s+)?cliente)?|seu\s+nome|cliente|name)\s*[\]}>]\s*,?\s*",
    re.IGNORECASE,
)

def _limpar_texto(text: str) -> str:
    """Normaliza espaços e pontuação após remoções."""
    text = re.sub(r"\s{2,}", " ", text)            # espaços duplos
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)   # espaço antes de pontuação
    text = re.sub(r"([,;:])\s*([.!?])", r"\2", text)  # vírgula órfã antes de ponto
    text = re.sub(r"^[\s,;:]+", "", text)          # pontuação no início
    return text.strip()


def _strip_non_pt(text: str) -> str:
    """Limpa a resposta do modelo:
    1. Remove caracteres CJK (alguns modelos às vezes vazam caracteres asiáticos).
    2. Remove placeholders de nome ('[nome]', '{nome do cliente}', etc.) que
       o modelo deixa literal quando não sabe o nome do cliente."""
    if not text:
        return text

    if _CJK_RE.search(text):
        logger.warning(f"[LLM] Caractere não-PT removido: {text[:80]!r}")
        text = _CJK_RE.sub("", text)
        text = _limpar_texto(text)

    if _NOME_PLACEHOLDER_RE.search(text):
        logger.warning(f"[LLM] Placeholder de nome removido: {text[:80]!r}")
        # Substitui por um espaço (preservando a separação entre palavras)
        text = _NOME_PLACEHOLDER_RE.sub(" ", text)
        text = _limpar_texto(text)
        # Corrige saudações que ficaram penduradas: "Olá !" → "Olá!"
        text = re.sub(r"\b(Olá|Oi|Opa|E aí)\s+([!?.])", r"\1\2", text)
        # Saudação seguida direto de palavra → insere vírgula: "Oi me conta" → "Oi, me conta"
        text = re.sub(r"\b(Olá|Oi|Opa|E aí)\s+(?=[A-Za-zÀ-ÿ])", r"\1, ", text)
        text = _limpar_texto(text)

    return text.strip()


# ── LLM call ───────────────────────────────────────────────────────────────────
async def _call_ollama(history: list, user_text: str, state: str, extra: str = "",
                       phone: str = "", sender: str = "", pricing: dict = None,
                       state_hint_override: str = "") -> str | None:
    messages = [{"role": "system", "content": _system_prompt(state, extra, pricing, state_hint_override)}]
    for h in history[-12:]:
        role = "assistant" if h.get("role") == "agente" else "user"
        messages.append({"role": role, "content": h.get("message", "")})
    messages.append({"role": "user", "content": user_text})

    payload = {
        "model": OLLAMA_MODEL_FAST,
        "messages": messages,
        "stream": False,
        "options": {
            "temperature": 0.75,        # Gemma é mais conservador — sobe levemente p/ soar humano
            "top_p": 0.92,
            "repeat_penalty": 1.15,     # evita Gemma repetir frases / soar de roteiro
            "num_predict": 350,         # Gemma tende a ser mais verboso — corta um pouco
        },
    }
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload)
            r.raise_for_status()
            content = ((r.json().get("message") or {}).get("content") or "").strip()
            content = _strip_non_pt(content)
            if content and phone:
                _ollama_failures.pop(phone, None)   # reset em caso de sucesso
            return content or None
    except Exception as e:
        logger.warning(f"[OLLAMA] Falhou: {e}")
        if phone:
            _ollama_failures[phone] = _ollama_failures.get(phone, 0) + 1
            fails = _ollama_failures[phone]
            logger.warning(f"[OLLAMA] Falhas consecutivas para {phone}: {fails}")
            if fails >= 3:
                _ollama_failures.pop(phone, None)
                await _notify_operator(
                    phone, sender,
                    custom_msg=(
                        f"⚠️ *Intervenção necessária*\n"
                        f"👤 {sender} ({phone})\n"
                        f"O bot falhou 3x seguidas — o cliente pode estar sem resposta.\n"
                        f"Verifique e responda manualmente se necessário."
                    )
                )
        return None


# ── Pipeline principal ─────────────────────────────────────────────────────────
def _norm_msg(s: str) -> str:
    """Normaliza mensagem para comparação de duplicata (ignora espaços/caixa/pontuação)."""
    s = (s or "").lower().strip()
    s = re.sub(r"[\s\W_]+", " ", s)
    return s.strip()


def _saudacao_horario() -> str:
    """Retorna 'Bom dia' / 'Boa tarde' / 'Boa noite' conforme a hora local."""
    from datetime import datetime as _dt
    h = _dt.now().hour
    if 5 <= h < 12:
        return "Bom dia"
    if 12 <= h < 18:
        return "Boa tarde"
    return "Boa noite"


# ── Detecção de bot automático (auto-resposta de empresa) ──────────────────────
# Restaurantes/lojas costumam ter auto-resposta no WhatsApp. Em prospecção
# outbound, nosso bot acaba "conversando" com o bot deles. Detectamos e paramos.
_AUTO_REPLY_PATTERNS = (
    "agradece seu contato", "agradecemos seu contato", "agradece o contato",
    "agradecemos o contato", "obrigado pelo contato", "obrigada pelo contato",
    "mensagem automática", "mensagem automatica", "resposta automática",
    "resposta automatica", "atendimento automático", "atendimento automatico",
    "atendente virtual", "este é um atendimento", "esta e um atendimento",
    "em breve retornaremos", "retornaremos em breve", "retornaremos o seu",
    "responderemos assim que", "assim que possível um", "logo retornaremos",
    "fora do horário", "fora do nosso horário", "horário de atendimento",
    "horário de funcionamento", "horario de funcionamento",
    "preencha o formulário", "preencha o formulario",
    "seja bem-vindo", "seja bem vindo", "seja muito bem-vindo",
    "bem-vindo(a)", "bem-vinda(o)", "boas-vindas", "boas vindas",
    "já vamos atender", "ja vamos atender", "já iremos atender",
    "aguarde um momento", "aguarde que", "por favor, aguarde", "por favor aguarde",
    "acesse o link do cardápio", "acesse o link do cardapio",
    "link do cardápio digital", "link do cardapio digital",
    "cardápio digital", "cardapio digital", "faça seu pedido pelo",
    "digite o número", "digite o numero", "responda com o número",
    "responda com o numero", "selecione uma opção", "selecione uma opcao",
    "escolha uma das opções", "escolha uma opção", "escolha uma opcao",
    "para falar com um atendente", "menu de atendimento", "nosso menu",
    "posso te ajudar com cardápio", "posso te ajudar com cardapio",
    "como podemos te ajudar", "como podemos ajudar",
)


def _parece_bot_automatico(text: str, history: list | None = None) -> bool:
    """True se a mensagem recebida parece de um bot de auto-resposta de empresa."""
    if not text or not text.strip():
        return False
    low = " " + text.lower().strip() + " "

    # 1. Frases típicas de auto-resposta
    if any(p in low for p in _AUTO_REPLY_PATTERNS):
        return True

    # 2. Menu numerado: 2+ itens tipo "1 - Cardápio", "2) Pedido", "[3] Atendente"
    if len(re.findall(r"(?:^|\n)\s*[\[(]?\d[\])]?\s*[-–.)]\s+\S", text)) >= 2:
        return True

    # 3. Mensagem idêntica a uma anterior do mesmo lado (bot repetindo em loop)
    if history:
        alvo = _norm_msg(text)
        if alvo and len(alvo) > 15:
            anteriores = [
                _norm_msg(h.get("message", "") or "")
                for h in history if h.get("role") == "cliente"
            ]
            if alvo in anteriores:
                return True

    return False


# ── Agente Revisor ─────────────────────────────────────────────────────────────
_REVISOR_SYSTEM = """Você é o REVISOR de mensagens de um vendedor HUMANO da ImagenAI
(fotos profissionais vendidas no WhatsApp). Sua função: receber a conversa e a
mensagem prestes a ser enviada, e devolver a versão final — reescrevendo só se
necessário.

═══════════════════════════════════════════════════════
PRIORIDADE 1 — JAMAIS REVELAR QUE É IA
═══════════════════════════════════════════════════════
A mensagem é de uma PESSOA. Se ela disser ou sugerir qualquer uma destas →
REESCREVA com uma desculpa humana natural:
• "sou uma IA / inteligência artificial / bot / assistente virtual"
• "não consigo processar / ouvir / ver / abrir"
• "sou baseado em texto / fui treinado / meu sistema"
• "como modelo de linguagem..."

EXEMPLO:
RUIM: "Como sou uma inteligência artificial, não consigo ouvir áudios. Por favor, escreva."
BOM:  "Opa! Recebi seu áudio mas tô sem conseguir ouvir direito agora. Me escreve rapidinho o que você precisa? 👍"

═══════════════════════════════════════════════════════
PRIORIDADE 2 — NÃO PARECER VENDEDOR DESESPERADO
═══════════════════════════════════════════════════════
REESCREVA quando a mensagem tiver:
• Vários gatilhos empilhados (ancoragem + urgência + prova social na mesma frase)
• Elogio falso ("que imagem incrível!", "adorei!", "que produto lindo!")
• Vários "!" ou emojis em sequência
• Tentativa de agendar horário/dia
• Discurso de telemarketing

EXEMPLO:
RUIM: "Que imagem incrível! Adorei! Imagina seu produto bombando! A agenda tá cheia mas te encaixo hoje! Fechado?"
BOM:  "Recebi! Me conta como você quer o resultado final que eu cuido do resto."

═══════════════════════════════════════════════════════
CHECKLIST FINAL (a mensagem deve passar em TODOS)
═══════════════════════════════════════════════════════
✓ Coerente com a conversa — não contradiz nada anterior
✓ Reage ao que o cliente disse por último
✓ Soa humana, simpática, calma — nunca afobada
✓ Máximo 3 linhas, UMA ideia só
✓ 100% português do Brasil
✓ Não repete mensagem já enviada antes
✓ Não inventa preço/prazo/pagamento

═══════════════════════════════════════════════════════
COMO RESPONDER
═══════════════════════════════════════════════════════
• Mensagem já 100% boa → devolva EXATAMENTE IGUAL.
• Qualquer problema → devolva a VERSÃO CORRIGIDA.

Responda APENAS com o texto final ao cliente. Sem aspas, sem prefixos
("Mensagem corrigida:", "Versão final:"), sem comentários, sem explicações."""


async def _revisar_mensagem(phone: str, history: list, proposta: str,
                            ultima_do_cliente: str = "") -> str:
    """Agente revisor: valida/corrige a mensagem usando a conversa inteira.
    Em caso de qualquer falha, devolve a proposta original (nunca bloqueia o envio)."""
    if not proposta or not proposta.strip() or not OLLAMA_ENABLED:
        return proposta

    # Monta a conversa em texto legível
    linhas = []
    for h in (history or [])[-20:]:
        autor = "CLIENTE" if h.get("role") == "cliente" else "VENDEDOR"
        msg = (h.get("message", "") or "").strip()
        if msg:
            linhas.append(f"{autor}: {msg}")
    conversa_txt = "\n".join(linhas) if linhas else "[início da conversa]"

    user_block = (
        f"CONVERSA ATÉ AGORA:\n{conversa_txt}\n\n"
        f"MENSAGEM QUE O VENDEDOR QUER ENVIAR AGORA:\n{proposta}\n\n"
        f"Revise e devolve a versão final (igual se já estiver boa)."
    )

    payload = {
        "model": OLLAMA_MODEL_FAST,
        "messages": [
            {"role": "system", "content": _REVISOR_SYSTEM},
            {"role": "user",   "content": user_block},
        ],
        "stream": False,
        "options": {
            "temperature": 0.3,         # revisão precisa ser estável
            "top_p": 0.9,
            "repeat_penalty": 1.1,
            "num_predict": 280,
        },
    }
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            r = await client.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload)
            r.raise_for_status()
            revisado = ((r.json().get("message") or {}).get("content") or "").strip()
        revisado = _strip_non_pt(revisado)
        # Limpa aspas/prefixos que o modelo às vezes adiciona
        revisado = revisado.strip().strip('"').strip("'").strip()
        for prefixo in ("Mensagem corrigida:", "Mensagem final:", "Versão final:",
                        "Resposta:", "Mensagem:"):
            if revisado.lower().startswith(prefixo.lower()):
                revisado = revisado[len(prefixo):].strip()
        # Sanidade: descarta revisão vazia ou absurdamente longa
        if not revisado or len(revisado) > len(proposta) * 3 + 200:
            return proposta
        if _norm_msg(revisado) != _norm_msg(proposta):
            logger.info(f"[REVISOR] Mensagem ajustada para {phone}: "
                        f"{proposta[:50]!r} → {revisado[:50]!r}")
        return revisado
    except Exception as e:
        logger.warning(f"[REVISOR] Falhou ({e}) — usando resposta original")
        return proposta


async def process_whatsapp_message(wa_message) -> str:
    """Wrapper com rede de segurança anti-duplicata.
    Se o pipeline gerar a MESMA mensagem que o bot acabou de enviar, suprime
    o envio — evita o cliente receber a saudação (ou qualquer texto) repetida."""
    phone = getattr(wa_message, "phone", "")

    # Captura a última mensagem do bot ANTES de processar
    _prev_bot = ""
    try:
        from board.models import Conversation as _ConvDup
        _hist_dup = _ConvDup.get_history(phone, limit=8)
        _prev_bot = next(
            (h.get("message", "") for h in reversed(_hist_dup) if h.get("role") == "agente"),
            ""
        )
    except Exception:
        pass

    response = await _process_message_impl(wa_message)

    # ── AGENTE REVISOR — valida/corrige a mensagem antes de enviar ────────────
    if response and response.strip():
        try:
            from board.models import Conversation as _ConvRev
            _hist_rev = _ConvRev.get_history(phone, limit=20)
            _msg_cliente = (getattr(wa_message, "text", "") or "").strip()
            _revisado = await _revisar_mensagem(phone, _hist_rev, response, _msg_cliente)
            if _revisado and _revisado.strip() and _norm_msg(_revisado) != _norm_msg(response):
                # O impl já salvou a versão original — atualiza no banco
                try:
                    _ConvRev.update_last_agent_message(phone, _revisado)
                except Exception:
                    pass
                response = _revisado
        except Exception as e:
            logger.warning(f"[REVISOR] Erro no wrapper ({e}) — mantém resposta original")

    # Rede de segurança: resposta idêntica à última do bot → não reenvia
    if response and _prev_bot and _norm_msg(response) == _norm_msg(_prev_bot):
        logger.warning(
            f"[DEDUP] Resposta idêntica à anterior — envio suprimido para {phone}: "
            f"{response[:70]!r}"
        )
        return ""

    return response


async def _process_message_impl(wa_message) -> str:
    phone      = wa_message.phone
    raw_text   = (wa_message.text or "").strip()
    media_type = getattr(wa_message, "media_type", "text")
    media_url  = getattr(wa_message, "media_url", "") or ""
    sender     = getattr(wa_message, "sender_name", "Cliente")

    try:
        from board.models import Conversation, Card, ClientProfile, ABTest

        # ── OPT-OUT LGPD (check antes de tudo) ────────────────────────────────
        try:
            from board.models import Optout as _Optout
            _low_raw = raw_text.lower()
            _is_optout_kw = any(kw in _low_raw for kw in _OPTOUT_KEYWORDS)
            if _is_optout_kw:
                _Optout.register(phone, reason=raw_text[:100])
                _resp_optout = (
                    "Tudo bem, vou remover seu número da nossa lista agora mesmo. "
                    "Se mudar de ideia é só entrar em contato."
                )
                # Salva no histórico
                try:
                    Conversation.save_message(phone=phone, message=raw_text,
                                              role="cliente", state="INICIANDO")
                    Conversation.save_message(phone=phone, message=_resp_optout,
                                              role="agente", state="INICIANDO")
                    from board.models import AuditLog as _AL
                    _AL.log("optout_auto", actor="bot", phone=phone,
                            details={"trigger": raw_text[:80]})
                except Exception:
                    pass
                logger.info(f"[OPTOUT] {phone} registrou opt-out: {raw_text[:50]}")
                return _resp_optout

            if _Optout.is_opted_out(phone):
                logger.info(f"[OPTOUT] {phone} já optou por sair — ignorando mensagem")
                return ""  # silêncio total para quem já fez opt-out
        except Exception:
            pass

        # ── FILTRO DE CONTEÚDO IMPRÓPRIO ──────────────────────────────────────
        if media_type == "text" and _contem_conteudo_improprio(raw_text):
            logger.warning(f"[FILTRO] Conteúdo impróprio bloqueado de {phone}: {raw_text[:60]}")
            try:
                Conversation.save_message(phone=phone, message=raw_text,
                                          role="cliente", state=current_state)
                Conversation.save_message(phone=phone, message=_RESP_CONTEUDO_IMPROPRIO,
                                          role="agente", state=current_state)
                from board.models import AuditLog as _ALf
                _ALf.log("conteudo_bloqueado", actor="bot", phone=phone,
                         details={"texto": raw_text[:120]})
            except Exception:
                pass
            return _RESP_CONTEUDO_IMPROPRIO

        history       = Conversation.get_history(phone, limit=20)
        current_state = Conversation.get_current_state(phone)

        # ── DETECÇÃO DE BOT AUTOMÁTICO ────────────────────────────────────────
        # Se o "cliente" é a auto-resposta de uma empresa (comum em prospecção
        # outbound), NÃO respondemos — a proposta já foi enviada no disparo.
        # Só voltamos a responder quando um HUMANO escrever algo de verdade.
        if media_type == "text" and _parece_bot_automatico(raw_text, history):
            logger.info(f"[AUTO-BOT] Auto-resposta detectada de {phone} — "
                        f"aguardando humano. Msg: {raw_text[:70]!r}")
            try:
                Conversation.save_message(phone=phone, message=raw_text,
                                          role="cliente", state=current_state)
                from board.models import AuditLog as _ALbot
                _ALbot.log("auto_bot_detectado", actor="bot", phone=phone,
                           details={"msg": raw_text[:120]})
            except Exception:
                pass
            return ""   # sem LLM, sem card — economiza energia

        # ── TIMEOUT DE CONVERSA ────────────────────────────────────────────
        if current_state not in (S_INICIANDO, S_FECHADO) and history:
            last_msg_time = history[-1].get("created_at", "")
            if last_msg_time:
                try:
                    last_dt = datetime.fromisoformat(str(last_msg_time).replace(" ", "T"))
                    hours_idle = (datetime.utcnow() - last_dt).total_seconds() / 3600
                    if hours_idle > CONV_TIMEOUT_HOURS:
                        logger.info(f"[PIPELINE] {phone} conversa expirada ({hours_idle:.0f}h) → INICIANDO")
                        current_state = S_INICIANDO
                except Exception:
                    pass

        # ── BOT PAUSADO → OPERADOR NO CONTROLE ────────────────────────────────
        try:
            from board.models import BotControl as _BotControl
            if _BotControl.is_paused(phone):
                _msg_paused = raw_text if media_type == "text" else f"[{media_type}]"
                Conversation.save_message(
                    phone=phone, message=_msg_paused,
                    role="cliente", state=current_state
                )
                logger.info(f"[PIPELINE] {phone} bot PAUSADO — mensagem salva, sem resposta automática")
                return ""   # sem resposta — o operador responde manualmente
        except Exception:
            pass

        logger.info(f"[PIPELINE] {phone} | {current_state} | {media_type}")

        # ── NOME DO CLIENTE ────────────────────────────────────────────────────
        # Carrega o nome salvo (ou '' se ainda não coletado)
        _cliente_nome = ClientProfile.get_nome(phone)

        # Se não temos o nome mas é um prospecto com nome cadastrado → usa direto
        if not _cliente_nome:
            try:
                from board.models import Prospect as _Prospect
                _p = _Prospect.get_by_phone(phone)
                if _p and (_p.get("nome") or "").strip():
                    _cliente_nome = _p["nome"].strip()
                    ClientProfile.save_nome(phone, _cliente_nome)
                    logger.info(f"[PIPELINE] Nome do prospecto carregado: {_cliente_nome}")
            except Exception:
                pass

        # ── LEAD DE ADS: detecta mensagem estruturada do formulário ─────────
        # Formato: "Meu nome é X ... Tipo: ... Quantidade: ... Prazo: ..."
        if media_type == "text" and raw_text.strip():
            _ads_nome_m = re.search(
                r"meu nome [ée]\s+([A-ZÀ-ÖØ-öø-ÿa-z][A-ZÀ-ÖØ-öø-ÿa-z\s]{1,30}?)(?:\s+e\s+|\s*[,.\n🔹]|\s*$)",
                raw_text, re.IGNORECASE
            )
            _has_tipo = re.search(r"tipo\s*:", raw_text, re.IGNORECASE)
            _has_qty  = re.search(r"quantidade\s*:", raw_text, re.IGNORECASE)

            if _has_tipo and _has_qty:
                # É um lead de ads com formulário estruturado
                _ads_nome  = _ads_nome_m.group(1).strip().split()[0].capitalize() if _ads_nome_m else None
                # Regex para extrair campos: para antes de \n, 🔹, ou próximo campo
                _FIELD_END = r"(?=\s*(?:\n|🔹|quantidade\s*:|prazo\s*:|poderia|me manda|$))"
                _tipo_m    = re.search(r"tipo\s*:\s*(.+?)" + _FIELD_END, raw_text, re.IGNORECASE)
                _FIELD_END2 = r"(?=\s*(?:\n|🔹|prazo\s*:|poderia|me manda|$))"
                _qty_m     = re.search(r"quantidade\s*:\s*(.+?)" + _FIELD_END2, raw_text, re.IGNORECASE)
                _FIELD_END3 = r"(?=\s*(?:\n|🔹|poderia|me manda|$))"
                _prazo_m   = re.search(r"prazo\s*:\s*(.+?)" + _FIELD_END3, raw_text, re.IGNORECASE)
                _ads_tipo  = _tipo_m.group(1).strip()  if _tipo_m  else "foto de produto"
                _ads_qty   = _qty_m.group(1).strip()   if _qty_m   else "1"
                _ads_prazo = _prazo_m.group(1).strip() if _prazo_m else None

                # Salva nome extraído
                if _ads_nome and not _cliente_nome:
                    ClientProfile.save_nome(phone, _ads_nome)
                    _cliente_nome = _ads_nome

                _nome_lead = _cliente_nome or "você"
                _pricing   = _get_pricing()
                _base_p    = int(_pricing.get("base_price", "50") or "50")
                pedidos_fch = Card.count_closed(phone)
                _is_first  = pedidos_fch == 0

                # Extrai quantidade máxima para orçamento
                _qty_num = 1
                _qty_max_m = re.search(r"(\d+)\s*(?:a|até|ate|–|-)\s*(\d+)", _ads_qty)
                if _qty_max_m:
                    _qty_num = int(_qty_max_m.group(2))
                else:
                    _solo_m = re.search(r"\d+", _ads_qty)
                    if _solo_m:
                        _qty_num = int(_solo_m.group())

                _total = _base_p * _qty_num

                if _is_first:
                    if _qty_num > 1:
                        # Múltiplas fotos: 1ª grátis, restantes pagas se gostar
                        _restantes = _qty_num - 1
                        ClientProfile.save_ads_pending(phone, _restantes, _ads_tipo)
                        # ── A/B: free_offer_framing ──────────────────────────
                        _ab_offer = ABTest.get_variant(phone, "free_offer_framing")
                        if _ab_offer:
                            _offer_txt = _ab_offer["text"].format(
                                restantes=f"*{_restantes} foto(s)*",
                                price=_base_p,
                                total=_restantes * _base_p,
                            )
                        else:
                            _offer_txt = (
                                f"a *primeira foto é 100% grátis* — você vê o resultado antes de qualquer compromisso.\n"
                                f"Se gostar do serviço, continuamos com as outras *{_restantes} foto(s)* por *R$ {_base_p} cada* (total R$ {_restantes * _base_p}).\n\n"
                                f"Me manda uma foto do seu produto que já começo! 📷"
                            )
                        _resp_ads = (
                            f"Olá, {_nome_lead}! Que ótimo ter você aqui 😊\n\n"
                            f"Vi seu pedido: *{_ads_tipo}* — {_ads_qty} foto(s)"
                            + (f" | Prazo: {_ads_prazo}" if _ads_prazo else "") + "\n\n"
                            + _offer_txt
                        )
                    else:
                        # Apenas 1 foto: totalmente grátis
                        _resp_ads = (
                            f"Olá, {_nome_lead}! Que ótimo ter você aqui 😊\n\n"
                            f"Vi seu pedido:\n"
                            f"📸 *{_ads_tipo}* — {_ads_qty} foto(s)"
                            + (f" | Prazo: {_ads_prazo}" if _ads_prazo else "") + "\n\n"
                            f"*Boa notícia:* o primeiro pedido é por nossa conta — sem custo! "
                            f"É pra você ver a qualidade antes de qualquer compromisso.\n\n"
                            f"Me manda uma foto do seu produto que já começo! 📷"
                        )
                else:
                    _resp_ads = (
                        f"Olá, {_nome_lead}! 😊\n\n"
                        f"Vi seu pedido — *{_ads_tipo}*, {_ads_qty} foto(s)"
                        + (f", prazo {_ads_prazo}" if _ads_prazo else "") + ".\n\n"
                        f"*Orçamento:* R$ {_base_p}/foto"
                        + (f" × {_qty_num} = *R$ {_total}*" if _qty_num > 1 else f" = *R$ {_base_p}*") + "\n"
                        f"Entrega em até 24h ✅\n\n"
                        f"Me manda uma foto do seu produto que já começo! 📷"
                    )

                Conversation.save_message(phone=phone, role="cliente", state=S_BRIEFING, message=raw_text)
                Conversation.save_message(phone=phone, role="agente",  state=S_BRIEFING, message=_resp_ads)
                logger.info(f"[ADS] Lead estruturado de {phone} ({_nome_lead}) — respondendo direto")
                return _resp_ads

        # Verifica (UMA vez) se o bot JÁ perguntou o nome em qualquer momento do
        # histórico — não só na última mensagem. Uma mídia no meio da conversa
        # não pode "apagar" o fato de já ter perguntado.
        _NOME_KWS = ("como posso te chamar", "pode me dizer seu nome",
                     "qual é o seu nome", "qual seu nome", "como você se chama")
        _msgs_bot = [h.get("message", "") or "" for h in history if h.get("role") == "agente"]
        _nome_ja_pedido = any(
            any(kw in m.lower() for kw in _NOME_KWS) for m in _msgs_bot
        )
        # Pediu o nome RECENTEMENTE? (só extrai nome se a pergunta foi nas 2
        # últimas mensagens do bot — tolera 1 mídia no meio, mas não "alguma vez".
        # Evita pegar nome de uma resposta de briefing tipo "Algo chamativo").
        _nome_pedido_recente = any(
            any(kw in m.lower() for kw in _NOME_KWS) for m in _msgs_bot[-2:]
        )

        # Se não temos o nome E o bot já perguntou o nome em algum momento →
        # a mensagem atual pode ser a resposta com o nome → extrai e salva
        if not _cliente_nome and media_type == "text" and raw_text.strip():
            if _nome_pedido_recente:
                _nome_extraido = _extract_name(raw_text)
                if _nome_extraido:
                    ClientProfile.save_nome(phone, _nome_extraido)
                    _cliente_nome = _nome_extraido
                    logger.info(f"[PIPELINE] Nome coletado para {phone}: {_nome_extraido}")

        # Se ainda não temos o nome, pedimos agora — mas só em estados iniciais
        # Em PRODUCAO/ENTREGA/AJUSTE/AGUARDANDO_PAG/FECHADO o cliente já passou pelo briefing
        _estado_inicial = current_state in (S_INICIANDO, S_BRIEFING, S_ORCAMENTO)
        if not _cliente_nome and media_type == "text" and _estado_inicial:
            if not _nome_ja_pedido:
                # Primeira mensagem do cliente — abertura A/B + saudação por horário,
                # sempre reagindo ao que a pessoa mandou.
                _saud = _saudacao_horario()
                _ab_abertura = None
                try:
                    _ab_abertura = ABTest.get_variant(phone, "abertura_primeiro_contato")
                except Exception:
                    pass
                _ab_hint = ""
                if _ab_abertura and (_ab_abertura.get("text") or "").startswith("AB_HINT:"):
                    _ab_hint = _ab_abertura["text"][len("AB_HINT:"):].strip()

                _extra_abertura = (
                    f"{_ab_hint}\n"
                    f"SAUDAÇÃO DO HORÁRIO: comece a mensagem exatamente com '{_saud}'.\n"
                    f"O cliente acabou de enviar a PRIMEIRA mensagem dele: \"{raw_text}\".\n"
                    f"Leve em conta o que ele disse — se foi uma pergunta, dúvida ou pedido, "
                    f"reaja a isso em 1 frase curta. Depois pergunte como pode chamá-lo. "
                    f"NÃO faça discurso de vendas, NÃO cite preço. Curtíssima: máximo 2 linhas."
                )
                _resp_nome = None
                if OLLAMA_ENABLED:
                    try:
                        _resp_nome = await _call_ollama(
                            history, raw_text, S_INICIANDO, _extra_abertura,
                            phone=phone, sender=sender, pricing=_get_pricing(),
                        )
                    except Exception as e:
                        logger.warning(f"[ABERTURA] LLM falhou ({e}) — usando template")
                if not _resp_nome or not _resp_nome.strip():
                    _resp_nome = f"{_saud}! Que bom ter você aqui. Como posso te chamar?"

                Conversation.save_message(
                    phone=phone, message=raw_text, role="cliente", state=current_state
                )
                Conversation.save_message(
                    phone=phone, message=_resp_nome, role="agente", state=current_state
                )
                _vk = _ab_abertura.get("variant_key", "?") if _ab_abertura else "template"
                logger.info(f"[PIPELINE] {phone} — abertura enviada (variante={_vk}, {_saud})")
                return _resp_nome

        # ── PROSPECTO RESPONDEU ────────────────────────────────────────────────
        try:
            from board.models import Prospect as _Prospect
            _Prospect.set_em_conversa(phone)
        except Exception:
            pass

        # ── IMAGEM RECEBIDA ────────────────────────────────────────────────────
        if media_type == "image" and media_url:
            await _notify_operator(phone, sender, media_url)

            # Estados de conversa (cliente ainda não confirmou): só guarda referência
            # — NÃO cria card pra não cair em "pronto pra gerar" prematuramente.
            _conversa_states = (S_INICIANDO, S_BRIEFING, S_ORCAMENTO)

            card = Card.get_active_by_phone(phone)
            if card:
                # Já existe card ativo (cliente já confirmou em algum momento) — atualiza ref
                Card.set_reference_and_prompt(card["id"], media_url, card.get("prompt") or "")
            elif current_state in _conversa_states:
                # Ainda conversando — só salva como pendente, sem criar card
                ClientProfile.set_pending_image(phone, media_url)
                logger.info(f"[CONVERSA] Imagem guardada como pendente para {phone} (sem criar card)")
            else:
                # Estados pós-confirmação sem card ativo (raro) — cria como antes
                Card.create(phone=phone, cliente_nome=sender, imagem_ref=media_url, prompt="")

            new_state = S_BRIEFING
            extra     = (
                "O cliente enviou uma imagem. NÃO elogie a imagem — proibido dizer "
                "'que visual incrível', 'que referência linda', 'adorei' ou qualquer "
                "elogio. NÃO descreva nem tente adivinhar o que tem na imagem. "
                "Faça só o básico em no máximo 2 frases curtas: (1) confirme que recebeu, "
                "(2) pergunte como ele quer o resultado final."
            )
            response  = await _call_ollama(history, "[cliente enviou imagem]", new_state, extra, pricing=_get_pricing()) if OLLAMA_ENABLED else None
            if not response:
                response = "Recebi sua imagem! Me conta como você quer o resultado final."

            Conversation.save_message(phone=phone, role="cliente", state=new_state, message="[imagem de referência]")
            Conversation.save_message(phone=phone, role="agente",  state=new_state, message=response)
            return response

        # ── ÁUDIO / VÍDEO RECEBIDO ─────────────────────────────────────────────
        # Resposta DETERMINÍSTICA — sem LLM. O modelo, sem "ouvir" o áudio, tende
        # a se revelar como IA. Aqui usamos uma desculpa humana e natural.
        if media_type in ("audio", "ptt", "voice", "video"):
            _eh_video = media_type == "video"
            _tipo = "vídeo" if _eh_video else "áudio"
            response = (
                f"Opa! Recebi seu {_tipo}, mas agora tô sem conseguir {'ver' if _eh_video else 'ouvir'} "
                f"direito por aqui. Me escreve rapidinho o que você precisa que eu já te respondo 👍"
            )
            Conversation.save_message(phone=phone, role="cliente", state=current_state, message=f"[{media_type}]")
            Conversation.save_message(phone=phone, role="agente",  state=current_state, message=response)
            return response

        # ── DOCUMENTO / OUTROS ARQUIVOS ────────────────────────────────────────
        if media_type not in ("text", "image") and (media_url or media_type in ("document", "file", "pdf")):
            await _notify_operator(phone, sender, media_url or "")

            # Guarda referência (sem criar card) se ainda em conversa
            _conversa_states = (S_INICIANDO, S_BRIEFING, S_ORCAMENTO)
            card = Card.get_active_by_phone(phone)
            if card and media_url:
                Card.set_reference_and_prompt(card["id"], media_url, card.get("prompt") or "")
            elif current_state in _conversa_states and media_url:
                ClientProfile.set_pending_image(phone, media_url)

            new_state = S_BRIEFING
            extra = (
                "O cliente enviou um arquivo/documento. NÃO tente adivinhar o que é — "
                "proibido perguntar 'é um catálogo? cardápio? campanha?' ou listar opções. "
                "PROIBIDO dizer que é IA, que 'não consegue processar' ou 'abrir' o arquivo. "
                "Faça só o básico em no máximo 2 frases curtas: (1) confirme que recebeu, "
                "(2) pergunte como ele quer o resultado final."
            )
            response = await _call_ollama(history, "[cliente enviou um arquivo]", new_state, extra, pricing=_get_pricing()) if OLLAMA_ENABLED else None
            if not response:
                response = "Recebi seu arquivo! Me conta como você quer o resultado final."

            Conversation.save_message(phone=phone, role="cliente", state=new_state, message=f"[{media_type}]")
            Conversation.save_message(phone=phone, role="agente",  state=new_state, message=response)
            return response

        # ── TEXTO / OUTROS ─────────────────────────────────────────────────────
        text  = raw_text or f"[{media_type}]"

        # Normaliza mensagens vazias / pontos soltos
        if re.fullmatch(r"[.\s…·]+", text):
            text = "[mensagem vazia]"

        extra = ""
        new_state = current_state

        # ── CONTADOR DE PEDIDOS DO CLIENTE (grátis vs. pago) ─────────────────
        pedidos_fechados = Card.count_closed(phone)
        primeiro_pedido  = pedidos_fechados == 0
        MAX_AJUSTES_GRATIS = 2  # limite de ajustes no pedido grátis

        # ── MEMÓRIA DE ESTILO DO CLIENTE ──────────────────────────────────────
        _style_memory = ClientProfile.get(phone)

        # ── CONTEXTO DO NOME (injetado em todos os prompts) ───────────────────
        if _cliente_nome:
            _nome_ctx = (
                f"NOME DO CLIENTE: {_cliente_nome}. "
                "Chame-o(a) pelo nome em TODAS as respostas — nunca use 'você', 'cliente' ou deixe sem nome."
            )
        else:
            _nome_ctx = (
                "ATENÇÃO: você AINDA NÃO SABE o nome do cliente. "
                "NÃO use nome nenhum. JAMAIS escreva '[nome]', '{nome}', '[nome do cliente]', "
                "'[NOME]' ou qualquer marcador de lugar. Escreva a frase de forma natural "
                "SEM citar nome — fale direto com a pessoa ('Oi!', 'Tudo bem?') como faria "
                "com alguém cujo nome você não pegou ainda."
            )

        # ── PREÇOS DINÂMICOS (banco, cache 60s) ──────────────────────────────
        _pricing = _get_pricing()
        _base_price = int(_pricing.get("base_price",        "50") or "50")
        _min_price  = int(_pricing.get("min_price",         "30") or "30")
        _abs_min    = int(_pricing.get("absolute_min_price","20") or "20")
        _pix_key    = _pricing.get("pix_key", "pix@teste.com") or "pix@teste.com"

        _pricing_ctx = (
            f"PEDIDOS FECHADOS: {pedidos_fechados} | "
            + ("ESTE PEDIDO É GRÁTIS (primeiro pedido do cliente). "
               "A imagem é entregue diretamente sem marca d'água — não há cobrança neste pedido. "
               f"O cliente tem direito a até {MAX_AJUSTES_GRATIS} ajustes gratuitos neste pedido. "
               "PROIBIDO mencionar Pix, chave pix ou qualquer cobrança — este pedido é 100% grátis. "
               "Nunca mencione pagamento, watermark ou 'versão final' durante o briefing ou ao confirmar."
               if primeiro_pedido else
               f"CLIENTE JÁ USOU O GRÁTIS — cobrar R$ {_base_price}/imagem normalmente "
               f"(mín. normal R$ {_min_price} | mínimo absoluto se insistir muito R$ {_abs_min}). "
               f"Preço total correto: preço unitário × quantidade de imagens. "
               f"Pix: {_pix_key}")
        )

        # ── LEAD DE ADS: detecta mensagem estruturada do formulário ─────────
        # Formato: "Olá! Meu nome é X ... Tipo: ... Quantidade: ... Prazo: ..."
        _ads_nome   = None
        _ads_tipo   = None
        _ads_qty    = None
        _ads_prazo  = None

        _ads_nome_m = re.search(
            r"meu nome [ée]\s+([A-ZÀ-ÖØ-öø-ÿa-z][A-ZÀ-ÖØ-öø-ÿa-z\s]{1,30}?)(?:\s+e\s+tenho|\s*[,\n]|\s*$)",
            text, re.IGNORECASE
        )
        if _ads_nome_m:
            _ads_nome = _ads_nome_m.group(1).strip().split()[0].capitalize()

        if re.search(r"tipo\s*:", text, re.IGNORECASE) and re.search(r"quantidade\s*:", text, re.IGNORECASE):
            _FEND1 = r"(?=\s*(?:\n|🔹|quantidade\s*:|prazo\s*:|poderia|me manda|$))"
            _FEND2 = r"(?=\s*(?:\n|🔹|prazo\s*:|poderia|me manda|$))"
            _FEND3 = r"(?=\s*(?:\n|🔹|poderia|me manda|$))"
            _tipo_m  = re.search(r"tipo\s*:\s*(.+?)" + _FEND1, text, re.IGNORECASE)
            _qty_m   = re.search(r"quantidade\s*:\s*(.+?)" + _FEND2, text, re.IGNORECASE)
            _prazo_m = re.search(r"prazo\s*:\s*(.+?)" + _FEND3, text, re.IGNORECASE)
            _ads_tipo  = _tipo_m.group(1).strip()  if _tipo_m  else None
            _ads_qty   = _qty_m.group(1).strip()   if _qty_m   else None
            _ads_prazo = _prazo_m.group(1).strip()  if _prazo_m else None

        _is_ads_lead = bool(_ads_tipo and _ads_qty)

        if _is_ads_lead:
            # Salva o nome extraído se ainda não tínhamos
            if _ads_nome and not _cliente_nome:
                ClientProfile.save_nome(phone, _ads_nome)
                _cliente_nome = _ads_nome
                logger.info(f"[ADS] Nome extraído: {_ads_nome} para {phone}")

            # Extrai quantidade numérica para calcular preço
            _qty_num = 1
            _qty_match = re.search(r"(\d+)\s*(?:a|até|–|-)\s*(\d+)", _ads_qty or "")
            if _qty_match:
                _qty_num = int(_qty_match.group(2))  # usa o máximo
            else:
                _qty_solo = re.search(r"\d+", _ads_qty or "")
                if _qty_solo:
                    _qty_num = int(_qty_solo.group())

            _nome_lead  = _cliente_nome or _ads_nome or "você"
            _valor_unit = 0 if primeiro_pedido else _base_price
            _total      = _valor_unit * _qty_num

            if primeiro_pedido:
                if _qty_num > 1:
                    _restantes = _qty_num - 1
                    ClientProfile.save_ads_pending(phone, _restantes, _ads_tipo)
                    # ── A/B: free_offer_framing ──────────────────────────────
                    _ab_offer2 = ABTest.get_variant(phone, "free_offer_framing")
                    if _ab_offer2:
                        _offer_txt2 = _ab_offer2["text"].format(
                            restantes=f"*{_restantes} foto(s)*",
                            price=_base_price,
                            total=_restantes * _base_price,
                        )
                    else:
                        _offer_txt2 = (
                            f"a *primeira foto é 100% grátis* — você vê o resultado antes de qualquer compromisso.\n"
                            f"Se gostar do serviço, continuamos com as outras *{_restantes} foto(s)* por *R$ {_base_price} cada* (total R$ {_restantes * _base_price}).\n\n"
                            f"Me manda uma foto do seu produto que já começo! 📷"
                        )
                    _resp_ads = (
                        f"Olá, {_nome_lead}! Que ótimo ter você aqui 😊\n\n"
                        f"Vi seu pedido: *{_ads_tipo}* — {_ads_qty} foto(s)"
                        + (f" | Prazo: {_ads_prazo}" if _ads_prazo else "") + "\n\n"
                        + _offer_txt2
                    )
                else:
                    _resp_ads = (
                        f"Olá, {_nome_lead}! Que ótimo ter você aqui 😊\n\n"
                        f"Vi seu pedido:\n"
                        f"📸 *{_ads_tipo}* — {_ads_qty} foto(s)"
                        + (f" | Prazo: {_ads_prazo}" if _ads_prazo else "") + "\n\n"
                        f"*Boa notícia:* o primeiro pedido é por nossa conta — sem custo! "
                        f"É pra você ver a qualidade antes de qualquer compromisso.\n\n"
                        f"Me manda uma foto do seu produto que já começo! 📷"
                    )
            else:
                _resp_ads = (
                    f"Olá, {_nome_lead}! 😊\n\n"
                    f"Vi seu pedido:\n"
                    f"📸 *{_ads_tipo}* — {_ads_qty} foto(s)"
                    + (f" | Prazo: {_ads_prazo}" if _ads_prazo else "") + "\n\n"
                    f"*Orçamento:* R$ {_base_price}/foto"
                    + (f" × {_qty_num} = *R$ {_total}*" if _qty_num > 1 else "") + "\n"
                    f"Entrega em até 24h ✅\n\n"
                    f"Me manda uma foto do seu produto que já começo! 📷"
                )

            new_state = S_BRIEFING
            Conversation.save_message(phone=phone, role="cliente", state=new_state, message=text)
            Conversation.save_message(phone=phone, role="agente",  state=new_state, message=_resp_ads)
            logger.info(f"[ADS] Lead estruturado detectado para {phone} — respondendo direto ao orçamento")
            return _resp_ads

        # ── PEDIDO DE PORTFÓLIO / EXEMPLOS ──────────────────────────────────
        _low_txt = text.lower()
        if any(kw in _low_txt for kw in _PORTFOLIO_KEYWORDS):
            _portfolio_resp = await _send_portfolio(phone)
            if _portfolio_resp:
                Conversation.save_message(phone=phone, role="cliente",
                                          state=current_state, message=text)
                Conversation.save_message(phone=phone, role="agente",
                                          state=current_state, message=_portfolio_resp)
                logger.info(f"[PORTFOLIO] Enviado para {phone}")
                return _portfolio_resp

        # ── PEDIDO DE ATENDENTE HUMANO ───────────────────────────────────────
        _words_txt = set(re.split(r"\W+", text.lower()))
        if _words_txt & _PEDE_HUMANO:
            await _notify_operator(
                phone, sender,
                custom_msg=(
                    f"🙋 *Cliente pediu atendimento humano*\n"
                    f"👤 {sender} ({phone})\n"
                    f"Mensagem: \"{text}\""
                )
            )
            resp_humano = (
                "Claro, vou chamar um atendente agora. Um momento!"
            )
            Conversation.save_message(phone=phone, role="cliente", state=current_state, message=text)
            Conversation.save_message(phone=phone, role="agente",  state=current_state, message=resp_humano)
            return resp_humano

        # ── AGUARDANDO PAGAMENTO: cliente aprovou, esperando Pix ─────────────
        if current_state == S_AGUARDANDO_PAG:
            _low_ap = text.lower()
            _words_ap = set(re.split(r"\W+", _low_ap))

            # ── Fotos pendentes de Ads: cliente confirmou que quer continuar ──
            _ads_pend_ap = ClientProfile.get_ads_pending(phone)
            _ads_ckw = {"continuar", "quero", "sim", "bora", "pode", "claro", "vamos", "vai", "top"}
            _ads_aw  = set(re.split(r"\W+", text.lower()))
            _ads_conf_ap = _is_confirmation(text) or (
                bool(_ads_aw & _ads_ckw) and not bool(_ads_aw & _NEGACOES) and "?" not in text
            )
            if _ads_pend_ap and _ads_conf_ap:
                _pend_n_ap  = _ads_pend_ap["qty"]
                _pend_tp_ap = _ads_pend_ap["tipo"]
                ClientProfile.clear_ads_pending(phone)
                # Cria cards para as fotos restantes (pagas)
                for _i in range(_pend_n_ap):
                    Card.create(
                        phone=phone, cliente_nome=_cliente_nome or sender,
                        imagem_ref="",
                        prompt=f"{_pend_tp_ap} [entregável {_i+1}/{_pend_n_ap}]",
                        valor=_base_price,
                    )
                _total_pend = _pend_n_ap * _base_price
                _resp_pend = (
                    f"Ótimo! 😊 Criei os pedidos para as outras *{_pend_n_ap} foto(s)*.\n"
                    f"Me manda as fotos de referência (pode mandar uma a uma) e vou gerando na sequência.\n"
                    f"O pagamento de *R$ {_total_pend}* é só após você aprovar tudo — sem pressa."
                )
                new_state = S_PRODUCAO
                Conversation.save_message(phone=phone, role="cliente", state=S_PRODUCAO, message=text)
                Conversation.save_message(phone=phone, role="agente",  state=S_PRODUCAO, message=_resp_pend)
                logger.info(f"[ADS_PENDING] {phone} confirmou — {_pend_n_ap} card(s) pago(s) criado(s)")
                return _resp_pend

            # Se o cliente recusou as fotos pendentes, limpa e segue normalmente
            if _ads_pend_ap and any(w in _low_ap for w in ["não", "nao", "agora não", "agora nao", "talvez", "depois"]):
                ClientProfile.clear_ads_pending(phone)
                _resp_recusa = "Sem problema! Qualquer hora que quiser as outras fotos é só chamar 😊"
                Conversation.save_message(phone=phone, role="cliente", state=S_AGUARDANDO_PAG, message=text)
                Conversation.save_message(phone=phone, role="agente",  state=S_AGUARDANDO_PAG, message=_resp_recusa)
                return _resp_recusa

            # Interesse B2B durante espera de pagamento (improvável, mas tratamos)
            if _words_ap & _INTERESSE_B2B:
                pass  # cai no handler de S_FECHADO abaixo não — só salva e responde

            if _words_ap & _PAGAMENTO:
                import sqlite3 as _sq_ap
                _db_ap = str(__import__('pathlib').Path(__file__).parent.parent / 'board' / 'board.db')
                _conn_ap = _sq_ap.connect(_db_ap)
                _ap_rows = _conn_ap.execute(
                    "SELECT COALESCE(SUM(valor),0) FROM cards "
                    "WHERE phone=? AND status='aguardando_pagamento' AND cobrado=0 AND valor>0",
                    (phone,)
                ).fetchone()
                _conn_ap.close()
                _total_ap = _ap_rows[0] or 0
                if _total_ap > 0:
                    _resp_ap = (
                        f"Pode mandar. O valor é *R$ {_total_ap}* no Pix: *{_pix_key}*\n"
                        f"Assim que confirmar, libero as imagens finais sem marca d'água."
                    )
                else:
                    _resp_ap = (
                        "Tudo certo. Assim que confirmar o pagamento, libero suas imagens finais."
                    )
            else:
                _resp_ap = (
                    "Assim que o pagamento confirmar, envio as imagens finais sem marca d'água. "
                    f"Pix: *{_pix_key}* — qualquer dúvida é só falar."
                )

            Conversation.save_message(phone=phone, role="cliente",
                                      state=S_AGUARDANDO_PAG, message=text)
            Conversation.save_message(phone=phone, role="agente",
                                      state=S_AGUARDANDO_PAG, message=_resp_ap)
            logger.info(f"[AGUARDANDO_PAG] {phone} — respondido, aguardando pagamento")
            return _resp_ap

        # ── PÓS-VENDAS: bot continua ativo, apenas registra o lead ──────────
        # (operador pode acompanhar pelo dashboard mas o bot não para)
        if current_state == S_POS_VENDAS:
            # Continua processando normalmente como FECHADO
            pass

        # ── FOTOS PENDENTES DE ADS em S_FECHADO: cliente confirma continuar ────
        if current_state == S_FECHADO:
            _ads_pend_fch = ClientProfile.get_ads_pending(phone)
            if _ads_pend_fch:
                # Confirmação padrão OU qualquer sinal positivo explícito ("continuar", "quero sim", etc.)
                _ads_confirm_kw = {"continuar", "quero", "sim", "bora", "pode", "claro",
                                   "quero sim", "vamos", "vai", "top", "combinado"}
                _ads_words = set(re.split(r"\W+", text.lower()))
                _ads_confirmed = _is_confirmation(text) or (
                    bool(_ads_words & _ads_confirm_kw)
                    and not bool(_ads_words & _NEGACOES)
                    and "?" not in text
                )
                if _ads_confirmed:
                    _pend_n_fch  = _ads_pend_fch["qty"]
                    _pend_tp_fch = _ads_pend_fch["tipo"]
                    ClientProfile.clear_ads_pending(phone)
                    for _i in range(_pend_n_fch):
                        Card.create(
                            phone=phone, cliente_nome=_cliente_nome or sender,
                            imagem_ref="",
                            prompt=f"{_pend_tp_fch} [entregável {_i+1}/{_pend_n_fch}]",
                            valor=_base_price,
                        )
                    _total_pend_fch = _pend_n_fch * _base_price
                    _resp_pend_fch = (
                        f"Ótimo! 😊 Criei os pedidos para as outras *{_pend_n_fch} foto(s)*.\n"
                        f"Me manda as fotos de referência (pode mandar uma a uma) que vou gerando na sequência.\n"
                        f"O pagamento de *R$ {_total_pend_fch}* é só após você aprovar tudo — sem pressa."
                    )
                    new_state = S_PRODUCAO
                    Conversation.save_message(phone=phone, role="cliente", state=S_PRODUCAO, message=text)
                    Conversation.save_message(phone=phone, role="agente",  state=S_PRODUCAO, message=_resp_pend_fch)
                    logger.info(f"[ADS_PENDING] {phone} confirmou em S_FECHADO — {_pend_n_fch} card(s) criado(s)")
                    return _resp_pend_fch
                elif any(w in text.lower() for w in ["não", "nao", "agora não", "agora nao", "depois", "talvez"]):
                    ClientProfile.clear_ads_pending(phone)
                    _resp_recusa_fch = "Sem problema! Se mudar de ideia é só chamar 😊"
                    Conversation.save_message(phone=phone, role="cliente", state=S_FECHADO, message=text)
                    Conversation.save_message(phone=phone, role="agente",  state=S_FECHADO, message=_resp_recusa_fch)
                    return _resp_recusa_fch

        # ── INTERESSE B2B em S_FECHADO ────────────────────────────────────────
        if current_state == S_FECHADO:
            _low_txt_fch = text.lower()
            _words_fch   = set(re.split(r"\W+", _low_txt_fch))
            # Palavras que indicam pedido de serviço (foto/imagem) — não é B2B
            _SERVICE_KW = {"foto", "fotos", "imagem", "imagens", "produto", "edição",
                           "edicao", "criar", "quero", "preciso", "mais"}
            _has_interesse = bool(_words_fch & _INTERESSE_B2B) or any(
                kw in _low_txt_fch for kw in _INTERESSE_B2B if " " in kw
            )
            # Cancela detecção B2B se a mensagem é claramente sobre o serviço de imagem
            # ou se usa só palavras genéricas como "quero" sem contexto de negócio
            _has_b2b_context = any(
                kw in _low_txt_fch
                for kw in ["sistema", "negócio", "negocio", "empresa", "bot",
                           "automatizar", "automação", "automacao", "ia ", "inteligência",
                           "inteligencia", "meu negócio", "meu negocio", "contrato", "como funciona"]
            )
            if _has_interesse and (_has_b2b_context or not (_words_fch & _SERVICE_KW)):
                # Cria lead de pós-vendas
                try:
                    from board.models import PosVendas as _PV
                    _pv_nome = sender or "Cliente"
                    _PV.create(phone, _pv_nome, text)
                except Exception as e:
                    logger.warning(f"[POS_VENDAS] Falha ao criar lead: {e}")

                # Notifica operador (sem pausar o bot)
                await _notify_operator(
                    phone, sender,
                    custom_msg=(
                        f"🤝 *Novo lead Pós-Vendas!*\n"
                        f"👤 {sender} ({phone})\n"
                        f"💬 Interesse em ter o sistema de IA no próprio negócio.\n"
                        f"📩 Mensagem: \"{text}\"\n\n"
                        f"ℹ️ Bot continua ativo — entre pelo seu número quando quiser assumir."
                    )
                )

                new_state = S_POS_VENDAS
                Conversation.save_message(phone=phone, role="cliente", state=S_POS_VENDAS, message=text)
                Conversation.save_message(phone=phone, role="agente",  state=S_POS_VENDAS, message=_RESP_INTERESSE_B2B)
                try:
                    from board.models import AuditLog as _ALpv
                    _ALpv.log("pos_vendas_interesse", actor="bot", phone=phone,
                              details={"msg": text[:80], "nome": sender})
                except Exception:
                    pass
                logger.info(f"[POS_VENDAS] {phone} — lead criado, bot mantido ativo")
                return _RESP_INTERESSE_B2B

        # ── DESPEDIDA EM FECHADO (evita LLM desnecessário) ───────────────────
        if current_state == S_FECHADO and (_words_txt & _DESPEDIDA) and len(_words_txt) <= 5:
            resp_tchau = "Disponha. Qualquer coisa que precisar, pode chamar."
            Conversation.save_message(phone=phone, role="cliente", state=S_FECHADO, message=text)
            Conversation.save_message(phone=phone, role="agente",  state=S_FECHADO, message=resp_tchau)
            return resp_tchau

        # ── COBRANÇA: cliente pergunta sobre pagamento/pix em outros estados ──
        # (em S_AGUARDANDO_PAG já tratamos acima)
        _words_pmt = set(re.split(r"\W+", text.lower()))
        if (_words_pmt & _PAGAMENTO) and current_state in (S_ENTREGA, S_AJUSTE, S_FECHADO):
            import sqlite3 as _sq_b
            _db_b = str(__import__('pathlib').Path(__file__).parent.parent / 'board' / 'board.db')
            _conn_b = _sq_b.connect(_db_b)
            _ap_rows = _conn_b.execute(
                "SELECT COALESCE(SUM(valor),0) FROM cards "
                "WHERE phone=? AND status='aguardando_pagamento' AND cobrado=0 AND valor>0",
                (phone,)
            ).fetchone()
            _pending = _conn_b.execute(
                "SELECT COUNT(*), COALESCE(SUM(valor),0) FROM cards "
                "WHERE phone=? AND status IN ('pronto','entregue','ajuste') AND valor>0",
                (phone,)
            ).fetchone()
            _conn_b.close()
            _ap_total = _ap_rows[0] or 0
            _pend_count, _pend_total = _pending

            if _ap_total > 0:
                resp_billing = (
                    f"Você tem imagens aprovadas aguardando pagamento.\n"
                    f"Total: *R$ {_ap_total}* — Pix: *{_pix_key}*\n"
                    f"Assim que confirmar, libero as versões finais sem marca d'água."
                )
            elif _pend_count > 0:
                resp_billing = (
                    f"O pagamento é acertado após você aprovar as imagens.\n"
                    f"Valor: *R$ {_pend_total}* via Pix: *{_pix_key}*\n"
                    f"Você vê a prévia primeiro e aprova, depois libero a versão final."
                )
            else:
                resp_billing = "Esse pedido foi gratuito, sem cobrança. Qualquer dúvida é só falar."

            Conversation.save_message(phone=phone, role="cliente", state=current_state, message=text)
            Conversation.save_message(phone=phone, role="agente",  state=current_state, message=resp_billing)
            logger.info(f"[BILLING] {phone} | ap_total={_ap_total}")
            return resp_billing

        # ── FECHADO / PÓS-VENDAS: cliente retorna → reinicia como novo pedido ─
        if current_state in (S_FECHADO, S_POS_VENDAS):
            # Fecha cards presos (robustez)
            _stuck = Card.get_active_by_phone(phone)
            if _stuck:
                Card.close_all_active(phone)
                logger.info(f"[PIPELINE] Limpeza de cards presos para {phone}")
            new_state = S_BRIEFING
            extra = (
                "Cliente retornou após uma venda anterior — já é cliente fiel. "
                "Cumprimente de forma calorosa e breve, como se conhecesse a pessoa. "
                "Pergunte o que precisa dessa vez sem repetir a apresentação da empresa."
            )

        elif current_state == S_INICIANDO:
            if _is_direct_generation_request(text):
                # Cliente já explicou o que quer na primeira mensagem — pula briefing
                new_state = S_ORCAMENTO
                extra = (
                    f"PEDIDO DIRETO RECEBIDO: o cliente já explicou o que quer na PRIMEIRA mensagem. "
                    f"NÃO faça nenhuma pergunta. NÃO peça nome do produto, tipo, estilo ou qualquer detalhe. "
                    f"O pedido é: '{text}'. "
                    f"Responda em no máximo 2 frases: (1) reconheça o pedido mostrando que entendeu, "
                    f"(2) apresente o orçamento (grátis se primeiro pedido, ou R${'{base_price}'} se já usou). "
                    f"Exemplo: 'Entendido, vou criar [resumo do pedido]! "
                    f"E melhor: a primeira imagem é por nossa conta. Posso começar?'"
                ).replace("{base_price}", str(_base_price))
                logger.info(f"[PIPELINE] {phone} — pedido direto em INICIANDO → ORCAMENTO")
            else:
                new_state = S_BRIEFING
                # ── A/B: briefing_opener ──────────────────────────────────────
                _ab_brf = ABTest.get_variant(phone, "briefing_opener")
                if _ab_brf:
                    _ab_brf_txt = _ab_brf["text"]
                    # Apenas injeta se for uma dica de estilo (prefixo AB_HINT)
                    if _ab_brf_txt.startswith("AB_HINT:"):
                        extra = _ab_brf_txt[len("AB_HINT:"):].strip() + (f"\n{extra}" if extra else "")
                logger.debug(f"[AB] briefing_opener={(_ab_brf or {}).get('variant_key')} para {phone}")

        elif current_state == S_BRIEFING and _is_direct_generation_request(text):
            # Em BRIEFING: cliente forneceu o pedido diretamente — encerra briefing
            new_state = S_ORCAMENTO
            extra = (
                f"PEDIDO DIRETO RECEBIDO: o cliente já especificou o que quer — NÃO faça mais perguntas. "
                f"NÃO pergunte nome do produto, tipo, estilo, uso ou qualquer outro detalhe. "
                f"O pedido é: '{text}'. "
                f"Reaja em 1 frase reconhecendo o pedido e apresente o orçamento "
                f"(grátis se primeiro pedido, R${'{base_p}'} se já usou). "
                f"Depois pergunte apenas se pode começar."
            ).replace("{base_p}", str(_base_price))
            logger.info(f"[PIPELINE] {phone} — pedido direto em BRIEFING → ORCAMENTO")

        elif current_state in (S_BRIEFING, S_ORCAMENTO) and _is_confirmation(text, history):
            new_state = S_PRODUCAO
            summary = await _summarize_briefing(history, text)
            # Busca quantidade em toda a conversa (o resumo pode omitir o número)
            _all_msgs = " ".join(h.get("message", "") for h in history if h.get("role") == "cliente")
            qty = _extract_quantity(f"{summary or ''} {_all_msgs} {text}")

            # Valor: 0 se é o primeiro pedido, ou preço negociado (R$30–R$50) caso contrário
            _valor_unit = 0 if pedidos_fechados == 0 else _extract_negotiated_price(history, default=50)

            # Card ativo existente vira o 1º entregável
            card = Card.get_active_by_phone(phone)
            if card:
                Card.update_status(card["id"], "pronto")
                if summary:
                    Card.update_prompt(card["id"], summary)
                # Atualiza valor no card existente
                _conn = __import__('sqlite3').connect(str(__import__('pathlib').Path(__file__).parent.parent / 'board' / 'board.db'))
                _conn.execute("UPDATE cards SET valor=? WHERE id=?", (_valor_unit, card["id"]))
                _conn.commit(); _conn.close()
                logger.info(f"[BOARD] Card #{card['id']} → pronto | valor=R${_valor_unit} (1/{qty})")
            else:
                # Aproveita imagem pendente (se cliente mandou referência durante a conversa)
                _pending_img = ClientProfile.get_pending_image(phone)
                card = Card.create(phone=phone, cliente_nome=sender, imagem_ref=_pending_img,
                                   prompt=summary or text, valor=_valor_unit)
                if _pending_img:
                    ClientProfile.clear_pending_image(phone)
                    logger.info(f"[BOARD] Card criado na confirmação com imagem pendente | valor=R${_valor_unit}")
                else:
                    logger.info(f"[BOARD] Card criado na confirmação | valor=R${_valor_unit}")

            # Cria cards extras para pedidos com múltiplas imagens
            for i in range(2, qty + 1):
                Card.create(
                    phone=phone, cliente_nome=sender, imagem_ref="",
                    prompt=f"{summary or text} [entregável {i}/{qty}]",
                    valor=_valor_unit,
                )
                logger.info(f"[BOARD] Card extra: entregável {i}/{qty} | valor=R${_valor_unit}")

            # Resposta de confirmação: 100% determinística — sem LLM, sem Pix, sem hallucination
            extra = "__AJUSTE_OVERRIDE__:Anotado, você recebe aqui em até 24h."

        elif current_state == S_PRODUCAO and any(
            w in text.lower()
            for w in ["desisti", "cancela", "cancelar", "nao quero mais", "não quero mais", "desistir"]
        ):
            # Tentativa de cancelamento — volta ao orçamento para recuperar
            new_state = S_ORCAMENTO
            extra = (
                "ALERTA: cliente quer cancelar! Use TODA a sua persuasão para reverter. "
                "Mostre empatia, descubra o motivo real, ofereça o grátis se ainda não usou, "
                "e não aceite a desistência sem antes tentar de verdade. Nunca diga que o pedido foi cancelado."
            )

        elif current_state == S_PRODUCAO and _is_approval(text):
            # Cliente aprova enquanto o pedido está em produção (estado preso ou antecipado)
            # Em ambos os casos: pedido ainda não entregou a prévia com watermark
            extra = (
                "__AJUSTE_OVERRIDE__:Fico feliz que está animado! 😊 "
                "Seu pedido está sendo preparado — você recebe aqui em breve para dar uma olhada!"
            )

        elif current_state == S_PRODUCAO and _is_adjustment_request(text):
            # Cliente pede mudança em pedido ainda em produção
            _prod_card = Card.get_active_by_phone(phone)
            _n_aj_p = Card.get_num_ajustes(_prod_card["id"]) if _prod_card else 0
            if primeiro_pedido and _n_aj_p >= MAX_AJUSTES_GRATIS:
                extra = (
                    f"__AJUSTE_OVERRIDE__:Você já usou os {MAX_AJUSTES_GRATIS} ajustes incluídos no teste grátis 😊 "
                    f"Para mais modificações, podemos fazer um pedido completo — R$ {_base_price} por imagem. "
                    f"Quer continuar?"
                )
                logger.info(f"[AJUSTE] Limite grátis atingido em produção para {phone}")
            else:
                new_state = S_AJUSTE
                vago = _is_vague_adjustment(text)
                extra = f"__AJUSTE_OVERRIDE__:{_ajuste_response(text, vago)}"
                if _prod_card:
                    Card.update_status(_prod_card["id"], "ajuste")
                    Card.increment_ajustes(_prod_card["id"])
                    logger.info(f"[BOARD] Card #{_prod_card['id']} → ajuste (S_PRODUCAO)")

        elif current_state in (S_ENTREGA, S_AJUSTE) and any(
            w in text.lower()
            for w in ["cancela", "cancelar", "desisti", "nao quero mais",
                      "não quero mais", "cancela tudo", "esquece"]
        ):
            # Tentativa de cancelamento após entrega — persuadir, não ajustar
            new_state = S_ENTREGA
            extra = (
                "ALERTA: cliente quer cancelar após receber a entrega! "
                "Mostre empatia genuína, descubra o que não agradou, "
                "ofereça um ajuste gratuito para resolver o problema. "
                "Nunca diga que cancelou. Nunca peça o que quer mudar como ajuste — "
                "primeiro valide a frustração, depois ofereça solução."
            )

        # ── S_AJUSTE: cliente está respondendo ao "o que quer mudar?" ──────────
        elif current_state == S_AJUSTE and not _is_approval(text):
            new_state = S_AJUSTE
            _words_aj = set(re.split(r"\W+", text.lower()))
            _wc_aj    = len([w for w in re.split(r"\W+", text.lower()) if w])
            if _words_aj & _PAGAMENTO:
                extra = (
                    "__AJUSTE_OVERRIDE__:O pagamento é acertado diretamente com nosso "
                    "atendente 😊 Me diz o que quer ajustar na imagem!"
                )
            elif _wc_aj <= 2 and not (_words_aj & _ELEMENTOS_VISUAIS):
                # Resposta curta SEM elemento visual = reconhecimento ("Ok", "Certo", "Tá")
                extra = "__AJUSTE_OVERRIDE__:Perfeito! Já estou trabalhando nisso 👍 Te mando em breve."
            else:
                # Resposta com direção — verifica limite de ajustes grátis
                card = Card.get_active_by_phone(phone)
                if card and primeiro_pedido:
                    _n_aj = Card.get_num_ajustes(card["id"])
                    if _n_aj >= MAX_AJUSTES_GRATIS:
                        extra = (
                            f"__AJUSTE_OVERRIDE__:Você já usou os {MAX_AJUSTES_GRATIS} ajustes incluídos no teste grátis 😊 "
                            f"Para mais modificações, podemos fazer um pedido completo — R$ {_base_price} por imagem. "
                            f"Quer continuar?"
                        )
                        logger.info(f"[AJUSTE] Limite de {MAX_AJUSTES_GRATIS} ajustes grátis atingido para {phone}")
                    else:
                        vago = _is_vague_adjustment(text)
                        extra = f"__AJUSTE_OVERRIDE__:{_ajuste_response(text, vago)}"
                        if not card:
                            summary = await _summarize_briefing(history, text)
                            card = {"id": Card.create(phone=phone, cliente_nome=sender, imagem_ref="", prompt=summary or text)["id"]}
                        Card.update_status(card["id"], "ajuste")
                        Card.increment_ajustes(card["id"])
                        summary = await _summarize_briefing(history, text)
                        if summary:
                            Card.update_prompt(card["id"], summary)
                        logger.info(f"[BOARD] Card #{card['id']} → ajuste ({_n_aj+1}/{MAX_AJUSTES_GRATIS}) (S_AJUSTE)")
                else:
                    vago = _is_vague_adjustment(text)
                    extra = f"__AJUSTE_OVERRIDE__:{_ajuste_response(text, vago)}"
                    if not card:
                        summary = await _summarize_briefing(history, text)
                        card = {"id": Card.create(phone=phone, cliente_nome=sender, imagem_ref="", prompt=summary or text)["id"]}
                    Card.update_status(card["id"], "ajuste")
                    if card:
                        Card.increment_ajustes(card["id"])
                    summary = await _summarize_briefing(history, text)
                    if summary:
                        Card.update_prompt(card["id"], summary)
                    logger.info(f"[BOARD] Card #{card['id']} → ajuste (S_AJUSTE)")

        # ── S_ENTREGA: lógica 3 caminhos ────────────────────────────────────
        elif current_state == S_ENTREGA and (
            _is_adjustment_request(text) or (
                # Mensagem curta com elemento visual = instrução implícita ("Azul escuro no fundo")
                len([w for w in re.split(r"\W+", text.lower()) if w]) <= 5
                and bool(set(re.split(r"\W+", text.lower())) & _ELEMENTOS_VISUAIS)
                and not bool(set(re.split(r"\W+", text.lower())) & _PAGAMENTO)
            )
        ):
            # Pedido explícito de mudança — verifica limite de ajustes grátis
            card = Card.get_active_by_phone(phone)
            if not card:
                summary = await _summarize_briefing(history, text)
                card = {"id": Card.create(phone=phone, cliente_nome=sender, imagem_ref="", prompt=summary or text)["id"]}
                logger.info(f"[BOARD] Card criado no ajuste para {phone}")

            _n_aj_e = Card.get_num_ajustes(card["id"]) if card else 0
            if primeiro_pedido and _n_aj_e >= MAX_AJUSTES_GRATIS:
                new_state = S_ENTREGA  # não muda de estado, só avisa
                extra = (
                    f"__AJUSTE_OVERRIDE__:Você já usou os {MAX_AJUSTES_GRATIS} ajustes incluídos no teste grátis 😊 "
                    f"Para mais modificações, podemos fazer um pedido completo — R$ {_base_price} por imagem. "
                    f"Quer continuar?"
                )
                logger.info(f"[AJUSTE] Limite de {MAX_AJUSTES_GRATIS} ajustes grátis atingido para {phone}")
            else:
                new_state = S_AJUSTE
                vago = _is_vague_adjustment(text)
                extra = f"__AJUSTE_OVERRIDE__:{_ajuste_response(text, vago)}"
                Card.update_status(card["id"], "ajuste")
                Card.increment_ajustes(card["id"])
                summary = await _summarize_briefing(history, text)
                if summary:
                    Card.update_prompt(card["id"], summary)
                logger.info(f"[BOARD] Card #{card['id']} → ajuste {_n_aj_e+1}/{MAX_AJUSTES_GRATIS if primeiro_pedido else '∞'} (S_ENTREGA)")

        elif current_state == S_ENTREGA and not _is_approval(text):
            # Neutro: pagamento, pergunta, curto — resposta contextual
            new_state = S_ENTREGA
            _low_n = text.lower()
            _words_n = set(re.split(r"\W+", _low_n))
            _wcount  = len([w for w in re.split(r"\W+", _low_n) if w])
            if _words_n & _PAGAMENTO:
                extra = (
                    "__AJUSTE_OVERRIDE__:O pagamento é acertado diretamente com nosso "
                    "atendente 😊 Gostou da imagem como ficou? Se quiser alguma mudança é só me dizer!"
                )
            elif _wcount <= 2:
                extra = (
                    "__AJUSTE_OVERRIDE__:Fico feliz! 😊 Gostou como ficou? "
                    "Se quiser alguma mudança é só falar — ajustes são gratuitos!"
                )
            else:
                extra = (
                    "INSTRUÇÃO PRIORITÁRIA: esta mensagem NÃO é pedido de ajuste. "
                    "NÃO diga 'Anotado', NÃO pergunte o que quer mudar. "
                    "Responda diretamente ao que o cliente disse e, ao final, pergunte "
                    "se aprova a imagem ou quer alguma mudança."
                )

        elif current_state in (S_ENTREGA, S_AJUSTE) and _is_approval(text):
            # ── Verifica se ainda há cards em pronto/ajuste (operador não subiu todos) ──
            _still_pending = Card.count_pending_uploads(phone)

            if _still_pending > 0:
                # Alguns cards ainda não foram entregues — aguarda o operador
                noun = "imagem" if _still_pending == 1 else "imagens"
                extra = (
                    f"__AJUSTE_OVERRIDE__:Que ótimo que gostou! 😊 "
                    f"Ainda tenho mais {_still_pending} {noun} para preparar — "
                    f"te mando assim que ficar pronta!"
                )
                new_state = S_ENTREGA
            else:
                # Todos os cards estão em 'entregue' → cliente aprovou tudo
                # Verifica se há valor a cobrar (pedido pago)
                _valor_entregue = Card.get_valor_total_entregue(phone)

                if _valor_entregue > 0:
                    # PAGO: move todos para aguardando_pagamento e pede o Pix
                    _n_ap = Card.set_all_aguardando_pagamento(phone)
                    new_state = S_AGUARDANDO_PAG
                    logger.info(f"[BOARD] {_n_ap} card(s) de {phone} → aguardando_pagamento")
                    extra = (
                        f"__AJUSTE_OVERRIDE__:Que ótimo! Agora é só fazer o Pix para liberar as versões finais sem marca d'água:\n\n"
                        f"*R$ {_valor_entregue}* → Pix: *{_pix_key}*\n\n"
                        f"Assim que confirmar o pagamento, envio tudo prontinho."
                    )
                else:
                    # GRÁTIS: fecha direto — sem marca d'água, sem aguardando pagamento
                    _n_cl = Card.close_all_active(phone)
                    new_state = S_FECHADO
                    logger.info(f"[BOARD] {_n_cl} card(s) grátis de {phone} → fechado direto (sem watermark)")
                    # Registra vitória no A/B (pedido grátis aprovado)
                    try:
                        ABTest.record_outcome(phone, "won")
                    except Exception:
                        pass

                    # Verifica se há fotos pendentes de lead de Ads
                    _ads_pend = ClientProfile.get_ads_pending(phone)
                    if _ads_pend:
                        _pend_n   = _ads_pend["qty"]
                        _pend_tp  = _ads_pend["tipo"]
                        _pend_tot = _pend_n * _base_price
                        extra = (
                            f"__AJUSTE_OVERRIDE__:Que ótimo que gostou! 🎉\n\n"
                            f"E sobre as outras *{_pend_n} foto(s)* do seu pedido — "
                            f"*{_pend_tp}* — saem por *R$ {_base_price} cada* "
                            f"(total *R$ {_pend_tot}*).\n"
                            f"Quer continuar com elas?"
                        )
                        logger.info(f"[ADS_PENDING] Oferta de {_pend_n} foto(s) restante(s) para {phone}")
                    else:
                        extra = (
                            "__AJUSTE_OVERRIDE__:Que ótimo que gostou! "
                            "Fico feliz que gostou do resultado 😊 "
                            "Qualquer coisa que precisar é só chamar!"
                        )

        # ── ATUALIZA RESUMO NO CARD EM TEMPO REAL ─────────────────────────────
        if current_state in (S_INICIANDO, S_BRIEFING, S_ORCAMENTO) and new_state != S_PRODUCAO:
            summary = await _summarize_briefing(history, text)
            if summary:
                card = Card.get_active_by_phone(phone)
                if card:
                    Card.update_prompt(card["id"], summary)
                else:
                    Card.create(phone=phone, cliente_nome=sender, imagem_ref="", prompt=summary)
                    logger.info(f"[BOARD] Card de briefing criado para {phone}")

        # ── ATUALIZA PROMPT DO CARD EM S_PRODUCAO (detalhes adicionais) ──────
        elif current_state == S_PRODUCAO and new_state == S_PRODUCAO:
            # Cliente continua detalhando estilo após confirmação → enriquece o prompt
            summary = await _summarize_briefing(history, text)
            if summary:
                card = Card.get_active_by_phone(phone)
                if card and card.get("status") == "pronto":
                    Card.update_prompt(card["id"], summary)
                    logger.info(f"[BOARD] Card #{card['id']} prompt atualizado em S_PRODUCAO")

        # ── SALVA ESTILO APÓS FECHAMENTO ──────────────────────────────────────
        if new_state == S_FECHADO:
            _active_for_style = Card.get_by_phone(phone)
            if _active_for_style and _active_for_style.get("prompt"):
                ClientProfile.save(phone, _active_for_style["prompt"])

        # ── INJETA MEMÓRIA DE ESTILO NO BRIEFING (cliente recorrente) ─────────
        if new_state in (S_BRIEFING, S_ORCAMENTO) and _style_memory and pedidos_fechados > 0:
            extra = f"ESTILO ANTERIOR DO CLIENTE: {_style_memory}\n{extra}".strip()

        # ── A/B: orcamento_apresentacao ───────────────────────────────────────
        # Injeta dica de estilo de apresentação de preço para o LLM quando estamos no funil
        if new_state in (S_BRIEFING, S_ORCAMENTO) and not extra.startswith("__AJUSTE_OVERRIDE__:"):
            _ab_orc = ABTest.get_variant(phone, "orcamento_apresentacao")
            if _ab_orc:
                _ab_orc_txt = _ab_orc["text"]
                if _ab_orc_txt.startswith("AB_HINT:"):
                    _orc_hint = _ab_orc_txt[len("AB_HINT:"):].strip().replace(
                        "{price}", str(_base_price)
                    )
                    extra = (f"{_orc_hint}\n{extra}" if extra else _orc_hint).strip()
            logger.debug(f"[AB] orcamento_apresentacao={(_ab_orc or {}).get('variant_key')} para {phone}")

        # ── A/B: objecao_preco_1 (primeira objeção de preço) ─────────────────
        _preco_obj_kw = {"caro", "muito", "custa", "barato", "desconto", "menos", "reduzir",
                         "salgado", "caro demais", "alto", "cai", "diminui"}
        _low_preco = text.lower()
        _is_price_obj = (
            current_state in (S_ORCAMENTO, S_BRIEFING)
            and bool(set(re.split(r"\W+", _low_preco)) & _preco_obj_kw)
            and any(kw in _low_preco for kw in ["r$", "preco", "preço", "valor", "custo",
                                                 "caro", "barato", "desconto", "menos", "reduz"])
            and not extra.startswith("__AJUSTE_OVERRIDE__:")
        )
        if _is_price_obj:
            _ab_obj = ABTest.get_variant(phone, "objecao_preco_1")
            if _ab_obj:
                _ab_obj_txt = _ab_obj["text"]
                if _ab_obj_txt.startswith("AB_HINT:"):
                    _obj_hint = _ab_obj_txt[len("AB_HINT:"):].strip()
                    extra = (f"{_obj_hint}\n{extra}" if extra else _obj_hint).strip()
            logger.debug(f"[AB] objecao_preco_1={(_ab_obj or {}).get('variant_key')} para {phone} | texto='{text[:40]}'")

        # Resposta de ajuste vem pré-gerada — não passa pelo vendedor
        if extra.startswith("__AJUSTE_OVERRIDE__:"):
            response = extra[len("__AJUSTE_OVERRIDE__:"):]
            logger.info(f"[AJUSTE] Resposta determinística: {response}")
        else:
            # Injeta nome + precificação em todos os estados de venda
            if new_state in (S_INICIANDO, S_BRIEFING, S_ORCAMENTO, S_PRODUCAO, S_FECHADO):
                extra = f"{_pricing_ctx}\n{extra}".strip()
            if _nome_ctx:
                extra = f"{_nome_ctx}\n{extra}".strip()

            # Se já enviamos mensagem de prospecção, não reapresentar a empresa
            _state_hint_override = ""
            if new_state == S_INICIANDO and any(h.get("role") == "agente" for h in history):
                _state_hint_override = (
                    "MOMENTO ATUAL: Prospecto respondeu sua mensagem de apresentação. "
                    "NÃO se apresente novamente nem repita o pitch inicial. "
                    "Responda ao que ele disse e descubra o que ele precisa de forma natural e direta."
                )

            response = await _call_ollama(history, text, new_state, extra, phone=phone, sender=sender, pricing=_pricing, state_hint_override=_state_hint_override) if OLLAMA_ENABLED else None
        if not response:
            response = _FALLBACKS.get(new_state, "Entendi! Me conta mais.")

        # ── FILTRO PÓS-LLM: remove menções de Pix/pagamento em pedidos grátis ─
        # O LLM às vezes ignora as instruções — corrigimos aqui de forma determinística
        if primeiro_pedido and new_state in (S_INICIANDO, S_BRIEFING, S_ORCAMENTO, S_PRODUCAO):
            _PIX_PHRASES = [
                "pix@teste.com", "ksoares1401@gmail.com", "pix@", "chave pix", "chave Pix",
                "envie o pix", "enviar o pix", "manda o pix", "mandou o pix",
                "aguardando pagamento", "aguardando o pagamento",
                "após o pagamento", "depois do pagamento",
            ]
            _has_pix = any(p.lower() in response.lower() for p in _PIX_PHRASES)
            if _has_pix:
                # Pega apenas a primeira frase limpa da resposta
                _clean_lines = []
                for _line in response.split("\n"):
                    _line = _line.strip()
                    if not _line:
                        continue
                    if any(p.lower() in _line.lower() for p in _PIX_PHRASES):
                        break
                    _clean_lines.append(_line)
                if _clean_lines:
                    response = "\n".join(_clean_lines)
                else:
                    response = _FALLBACKS.get(new_state, "Entendi! Me conta mais.")
                logger.info(f"[FILTRO] Menção de Pix removida da resposta (pedido grátis)")

        Conversation.save_message(phone=phone, role="cliente", state=new_state, message=text)
        Conversation.save_message(phone=phone, role="agente",  state=new_state, message=response)

        logger.info(f"[PIPELINE] {current_state}→{new_state} | {response[:60]}...")
        return response

    except Exception as e:
        logger.error(f"[PIPELINE ERROR] {e}", exc_info=True)
        return "Desculpa, deu um probleminha aqui. Pode mandar de novo?"
