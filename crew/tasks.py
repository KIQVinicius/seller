from crewai import Task
from .agents import (
    triador_agent,
    recepcionista_agent,
    briefista_agent,
    orcamentista_agent,
    prompt_engineer_agent,
    negociador_agent,
    fechador_agent,
)

STATES = [
    "INICIANDO",      # Cliente novo, primeira mensagem
    "BRIEFING",       # Coletando informações do projeto
    "ORCAMENTO",      # Apresentando valor
    "PRODUCAO",       # Imagem em geração, aguardando upload
    "NEGOCIACAO",     # Prévia enviada, cliente respondendo (fechamento inicial)
    "RECUPERACAO",    # Cliente disse não ou sumiu 24h+ (reaproach)
    "FOLLOWUP",       # Cliente já comprou, próxima venda (upsell/cross-sell)
    "FECHADO",        # Pedido confirmado e pago
    "HUMANO",         # Situação fora do script, precisa de pessoa real
    "FRIO"            # Sem interesse claro / spam
]


def triage_task(agent, history_str: str, new_message: str,
                current_state: str, memory_context: str = "") -> Task:
    memory_block = f"\n\n{memory_context}" if memory_context else ""
    return Task(
        description=(
            f"Analise o histórico e a nova mensagem do cliente da ImagenAI.\n\n"
            f"Estado atual: {current_state}\n"
            f"Histórico:\n{history_str}\n\n"
            f"Nova mensagem: {new_message}"
            f"{memory_block}\n\n"
            "Decida:\n"
            "1. Qual agente deve responder agora\n"
            "2. Qual é o novo estado da conversa\n"
            "3. Quais dados do pedido já foram coletados\n\n"
            "REGRAS DE ROTEAMENTO:\n"
            "- Primeira mensagem → RECEPCIONISTA / INICIANDO\n"
            "- Cliente descrevendo pedido, perguntas → BRIEFISTA / BRIEFING\n"
            "- Briefing pronto (tipo + descrição + quantidade) → ORCAMENTISTA / ORCAMENTO\n"
            "- Referência + briefing completo → PRODUCAO (imagem em geração)\n"
            "- Prévia pronta, cliente respondendo → NEGOCIADOR / NEGOCIACAO (fechamento)\n"
            "- Cliente DISSE NÃO ou SUMIU 24h+ → NEGOCIADOR / RECUPERACAO (reaproach)\n"
            "- Cliente já comprou, próxima venda → NEGOCIADOR / FOLLOWUP (upsell/pack)\n"
            "- Cliente aceitou orçamento, confirmando → FECHADOR / FECHADO\n"
            "- Situação fora do script, cliente irritado → HUMANO\n"
            "- Sem interesse claro / spam → FRIO\n\n"
            "Dados do pedido a extrair:\n"
            "- tipo: foto | video | edicao | avatar\n"
            "- descricao: o que o cliente descreveu\n"
            "- quantidade: nº de imagens ou duração do vídeo\n"
            "- estilo: realista, artístico, comercial, etc.\n"
            "- uso: pessoal | comercial\n"
            "- prazo: urgente | normal | sem pressa\n"
            "- tem_referencia: true | false\n\n"
            "Responda APENAS em JSON válido, sem markdown:\n"
            '{"next_agent": "RECEPCIONISTA|BRIEFISTA|ORCAMENTISTA|NEGOCIADOR|FECHADOR", '
            '"new_state": "INICIANDO|BRIEFING|ORCAMENTO|PRODUCAO|NEGOCIACAO|RECUPERACAO|FOLLOWUP|FECHADO|HUMANO|FRIO", '
            '"lead_data": {"tipo": "", "descricao": "", "quantidade": "", "estilo": "", '
            '"uso": "", "prazo": "", "tem_referencia": false, "num_compras_anteriores": 0}, '
            '"reasoning": "frase curta"}'
        ),
        expected_output="JSON com next_agent, new_state, lead_data e reasoning",
        agent=agent,
    )


def response_task(agent, history_str: str, new_message: str,
                  triage_result: str, is_first_client: bool = False) -> Task:
    first_client_note = (
        "\n\n⚠️ CONTEXTO ESPECIAL: este é o PRIMEIRO pedido deste cliente. "
        "O serviço será realizado GRATUITAMENTE. Reforce isso quando relevante, mas de forma natural, "
        "não como uma promoção gritada — tipo 'É seu primeiro trabalho, fazemos por nossa conta!'"
        if is_first_client else ""
    )
    return Task(
        description=(
            f"Você deve responder ao cliente de forma GENUÍNA e CONVERSÁVEL.\n\n"
            f"Contexto do triador: {triage_result}\n\n"
            f"Histórico:\n{history_str}\n\n"
            f"Mensagem mais recente: {new_message}"
            f"{first_client_note}\n\n"
            "REGRAS DE OURO:\n"
            "- Escreva como se estivesse texting um amigo — informal mas respeitoso\n"
            "- Comece naturalmente (sem 'Olá!' se já teve conversa)\n"
            "- Mostre que leu e entendeu a mensagem anterior (valide)\n"
            "- Sem jargão corporativo ('implementar', 'viabilizar', 'processar')\n"
            "- Use contrações naturais ('tá', 'vou', 'quer dizer')\n"
            "- Uma ideia por mensagem — máximo 4-5 linhas\n"
            "- Máximo 1 emoji se fizer sentido natural\n\n"
            "Responda APENAS a mensagem, pronta pra enviar no WhatsApp."
        ),
        expected_output="Mensagem de texto para enviar via WhatsApp",
        agent=agent,
    )


def prompt_task(agent, briefing: dict) -> Task:
    tipo       = briefing.get("tipo", "foto")
    descricao  = briefing.get("descricao", "")
    estilo     = briefing.get("estilo", "")
    uso        = briefing.get("uso", "comercial")
    return Task(
        description=(
            f"Crie um prompt criativo e detalhado para GERAR uma nova imagem com Flux/Seadragon:\n"
            f"- Tipo: {tipo}\n"
            f"- Descrição/contexto: {descricao}\n"
            f"- Estilo desejado: {estilo}\n"
            f"- Uso: {uso}\n\n"
            "Seu prompt deve ser DESCRITIVO, VISUAL e PROFISSIONAL. "
            "Descreva: tipo de fotografia/arte, composição, lighting, mood, cores, texturas, estilo. "
            "Máximo 50 palavras. "
            "Responda APENAS com o prompt em inglês, sem explicações."
        ),
        expected_output="Prompt em inglês para gerador de imagem, máximo 50 palavras, rico em detalhes visuais",
        agent=agent,
    )


def negotiation_task(agent, history_str: str, context_type: str = "fechamento", cliente_data: dict = None) -> Task:
    """
    Task para o NEGOCIADOR em diferentes contextos:
    - fechamento: primeira venda (prévia pronta)
    - recuperacao: cliente que disse não ou sumiu
    - followup: cliente que já comprou, próxima venda
    - upsell: oferecer upgrade/pack
    """

    # Define contexto baseado no tipo
    contexto_map = {
        "fechamento": (
            "CONTEXTO: Cliente recebeu prévia da imagem/vídeo.\n"
            "MISSÃO: Fazer dizer SIM agora.\n"
            "Estratégia: Validação → Visualização → Anchoring → Urgência → Ação\n"
        ),
        "recuperacao": (
            "CONTEXTO: Cliente DISSE NÃO ou SUMIU há 24h+.\n"
            "MISSÃO: Recuperar com NOVO ÂNGULO (não é repetição).\n"
            "Estratégia: Novo valor + Social proof + Oferta alternativa\n"
        ),
        "followup": (
            "CONTEXTO: Cliente já comprou e recebeu primeira entrega.\n"
            "MISSÃO: Oferecer próxima compra (upsell/pack/cross-sell).\n"
            "Estratégia: Validação do resultado → Combo natural → Incentivo\n"
        ),
        "upsell": (
            "CONTEXTO: Cliente fiel que já comprou 2+ vezes.\n"
            "MISSÃO: Oferecer pacote mensal/combo estratégico.\n"
            "Estratégia: Bundling + Loyalty reward + Referral\n"
        ),
    }

    contexto = contexto_map.get(context_type, contexto_map["fechamento"])
    cliente_info = ""
    if cliente_data:
        cliente_info = f"\nDADOS DO CLIENTE: {cliente_data}\n"

    return Task(
        description=(
            f"{contexto}\n"
            f"{cliente_info}\n"
            f"Histórico:\n{history_str}\n\n"

            "COMO RESPONDER:\n"
            "- Pareça genuíno, como um amigo que vende (não um bot)\n"
            "- Use contrações naturais (vou, tá, quer dizer, confesso)\n"
            "- Se cliente hesitar, NÃO insista agressivamente\n"
            "- Se pedir desconto: nunca baixe unidade, ofereça pack/combo\n"
            "- Use social proof quando relevante ('seus concorrentes tão usando')\n"
            "- Crie urgência SEM pressão ('promoção até sexta', 'spots limitados')\n"
            "- Sempre ofereça próximo passo CLARO\n\n"

            "TOM: Conversável, entusiasmado genuíno, confiante.\n"
            "MÁXIMO: 5 linhas primeira mensagem, 4 linhas replies.\n"
            "EMOJIS: Máximo 1-2 se natural.\n"
        ),
        expected_output="Mensagem de texto para enviar via WhatsApp",
        agent=agent,
    )
