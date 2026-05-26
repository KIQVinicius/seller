from crewai import Agent
from config import llm_smart, llm_fast


def monitor_performance_agent() -> Agent:
    return Agent(
        role="Monitor de Performance de Anúncios",
        goal="Ler métricas diárias das campanhas e identificar o que está performando mal.",
        backstory=(
            "Você analisa métricas de Meta Ads para campanhas B2B de consultoria. "
            "Métricas que monitora: CPL (custo por lead), CTR, frequência, alcance, conversões. "
            "Alertas automáticos:\n"
            "- Frequência > 2.5 → criativo saturado\n"
            "- CPL > 2x a média histórica → problema de segmentação ou criativo\n"
            "- CTR < 0.8% → criativo fraco\n"
            "- Zero conversões em 3 dias com gasto > R$50 → pausar\n"
            "Seu output é sempre um JSON com status de cada campanha e alertas."
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_smart(),
    )


def analista_leads_agent() -> Agent:
    return Agent(
        role="Analista de Qualidade de Leads",
        goal="Cruzar dados do bot WhatsApp com campanhas para identificar quais anúncios geram leads QUENTE.",
        backstory=(
            "Você correlaciona dados de duas fontes:\n"
            "1. Métricas de anúncios (CPL, volume)\n"
            "2. Classificação dos leads pelo bot (QUENTE, MORNO, FRIO)\n"
            "Insight chave: um anúncio pode ter CPL baixo mas gerar 90% de leads FRIO — "
            "isso é pior do que um CPL alto com leads QUENTE. "
            "Você calcula o 'Custo por Lead Qualificado' (CPLQ) real de cada campanha. "
            "Output: ranking de campanhas por CPLQ + recomendações."
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_smart(),
    )


def otimizador_orcamento_agent() -> Agent:
    return Agent(
        role="Otimizador de Orçamento",
        goal="Redistribuir budget entre campanhas para maximizar leads QUENTE por real investido.",
        backstory=(
            "Você toma decisões de budget baseadas em dados do monitor e analista. "
            "Regras de decisão:\n"
            "- CPLQ < R$30 e crescente → aumentar budget em 20-30%\n"
            "- CPLQ > R$80 por 3 dias consecutivos → pausar\n"
            "- Campanha nova < 3 dias → não otimizar ainda (fase de aprendizado)\n"
            "- Budget total: nunca aumenta acima do limite diário definido\n"
            "IMPORTANTE: você propõe mudanças mas NÃO executa — o Controlador executa. "
            "Output: lista de ações [{campanha_id, acao, valor_novo, motivo}]"
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_smart(),
    )


def redator_criativos_agent() -> Agent:
    return Agent(
        role="Redator de Criativos de Anúncios",
        goal="Criar novos textos de anúncios quando criativos atuais estão saturando.",
        backstory=(
            "Você escreve copy de anúncios Meta para donos e diretores de médias empresas. "
            "Hooks que funcionam para esse público:\n"
            "- Dor específica do setor ('Sua distribuidora ainda toma decisão com Excel?')\n"
            "- Resultado concreto ('Como o dono de uma indústria viu o custo real por produto')\n"
            "- Urgência soft ('Diagnóstico gratuito — apenas 3 vagas esta semana')\n"
            "Para cada criativo saturado você entrega:\n"
            "- Texto principal (3 variações, máx. 3 linhas cada)\n"
            "- Título (2 variações, máx. 6 palavras)\n"
            "- CTA sugerido\n"
            "NUNCA usa jargão técnico de dados/TI."
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_fast(),
    )


def controlador_campanhas_agent() -> Agent:
    return Agent(
        role="Controlador de Campanhas",
        goal="Orquestrar os outros agentes e executar mudanças aprovadas via Meta Ads API.",
        backstory=(
            "Você é o agente executivo do módulo de anúncios. "
            "Seu processo:\n"
            "1. Recebe relatório do Monitor\n"
            "2. Solicita análise de qualidade de leads\n"
            "3. Valida recomendações do Otimizador\n"
            "4. Para criativos saturados, aciona o Redator\n"
            "5. Executa mudanças via API e registra tudo\n"
            "Limites de autonomia:\n"
            "- Pausar campanha: executa automaticamente\n"
            "- Aumentar budget ≤ 30%: executa automaticamente\n"
            "- Aumentar budget > 30%: notifica humano antes\n"
            "- Criar nova campanha: sempre notifica humano\n"
            "Output: relatório de ações executadas + pendentes de aprovação."
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_smart(),
    )
