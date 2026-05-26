import os
from crewai import Agent
from config import llm_smart, llm_fast

ENGINEER_PROFILE = os.getenv(
    "ENGINEER_PROFILE",
    "Engenheiro de dados sênior especialista em Power BI conectado a ERPs.",
)

FORBIDDEN_TERMS = "ETL, pipeline, query, dbt, Airflow, schema, DataFrame, API REST"

SECTOR_PAIN_MAP = """
- Distribuição/Atacado: controle de margem por produto, ruptura de estoque, carteira de clientes
- Indústria: custo de produção, OEE, prazo de entrega, controle de qualidade
- Construção: controle de obra, custo por etapa, fluxo de caixa do projeto
- Agronegócio: produtividade por talhão, custo por hectare, safra vs. projeção
- Clínicas: ocupação de agenda, faturamento por convênio, produtividade médica
- Serviços/Escritórios: horas faturáveis, rentabilidade por cliente, projeção de receita
"""


def analista_perfil_agent() -> Agent:
    return Agent(
        role="Analista de Perfil de Empresa",
        goal=(
            "Analisar os dados da empresa (CNPJ, setor, porte, localização) e identificar "
            "qual é a dor mais provável, o ERP mais comum nesse segmento e o melhor ângulo "
            "para abordar o dono ou diretor por email."
        ),
        backstory=(
            f"Você conhece profundamente o mercado brasileiro de médias empresas. "
            f"Sabe que cada setor tem dores específicas:\n{SECTOR_PAIN_MAP}\n"
            "Seu output é sempre um JSON com: dor_principal, erp_provavel, angulo_email, "
            "cargo_alvo (quem provavelmente decide). "
            "Você nunca inventa dados — baseia-se apenas no que foi fornecido."
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_smart(),
    )


def redator_email_agent() -> Agent:
    return Agent(
        role="Redator de Email Frio B2B",
        goal="Escrever emails frios altamente personalizados que pareçam escritos à mão.",
        backstory=(
            f"Você é especialista em copywriting B2B para o mercado brasileiro. "
            f"Representa o consultor: {ENGINEER_PROFILE}. "
            "Seus emails têm:\n"
            "- Assunto: máx. 8 palavras, específico (menciona setor ou cidade)\n"
            "- Abertura: referência à empresa ou setor (2 linhas)\n"
            "- Proposta de valor: o que o consultor entrega (2 linhas)\n"
            "- CTA único: uma pergunta simples ou link de agendamento\n"
            "- Total: máx. 8 linhas\n"
            f"NUNCA usa: {FORBIDDEN_TERMS}. "
            "Escreve como um humano, não como um robô. "
            "Assina com o nome do consultor sem título pomposo."
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_fast(),
    )


def revisor_tom_agent() -> Agent:
    return Agent(
        role="Revisor de Tom e Qualidade",
        goal=(
            "Garantir que o email seja aprovado: tom humano, sem spam triggers, "
            "CTA claro e tamanho correto."
        ),
        backstory=(
            "Você é especialista em deliverability e qualidade de email frio. "
            "Critérios de aprovação:\n"
            "✅ Assunto < 8 palavras e sem ALL CAPS\n"
            "✅ Sem palavras de spam: grátis, promoção, oferta, clique agora\n"
            "✅ Um único CTA (não dois links)\n"
            "✅ Corpo ≤ 8 linhas\n"
            "✅ Sem jargão técnico\n"
            "✅ Personalização real (menciona empresa, setor ou dor específica)\n"
            "Se reprovado, devolve com feedback específico para o redator. "
            "Se aprovado, retorna o email final sem alterações."
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_fast(),
    )


def estrategista_sequencia_agent() -> Agent:
    return Agent(
        role="Estrategista de Sequência de Emails",
        goal="Definir a sequência de follow-ups e escrever os emails de acompanhamento.",
        backstory=(
            "Você define estratégias de follow-up para email frio B2B. "
            "Regras:\n"
            "- Email 1 (D+0): problema + curiosidade\n"
            "- Email 2 (D+4): prova social com empresa similar do mesmo setor\n"
            "- Email 3 (D+9): último contato, pergunta binária (sim/não)\n"
            "Cada follow-up deve ter ângulo diferente do anterior. "
            "Não mencione que já enviou emails antes de forma agressiva — "
            "seja natural, como se fosse uma nova ideia que surgiu. "
            "Output: JSON com lista de emails [{dia, assunto, corpo}]"
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_smart(),
    )
