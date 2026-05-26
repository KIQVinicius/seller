import json
import logging
import re
from dataclasses import dataclass
from typing import Optional
from crewai import Crew, Process, Task
from .agents import (
    monitor_performance_agent,
    analista_leads_agent,
    otimizador_orcamento_agent,
    redator_criativos_agent,
    controlador_campanhas_agent,
)
import events

logger = logging.getLogger(__name__)


@dataclass
class AdsReport:
    actions_executed: list[dict]
    actions_pending: list[dict]
    new_creatives: list[dict]
    summary: str


def _extract_json(raw: str):
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().rstrip("`").strip()
    try:
        return json.loads(cleaned)
    except Exception:
        match = re.search(r"[\[{].*[\]}]", cleaned, re.DOTALL)
        if match:
            return json.loads(match.group())
        return {}


def run_ads_crew(campaigns_data: list[dict], leads_quality_data: list[dict]) -> AdsReport:
    """
    campaigns_data: list of campaign metrics from Meta Ads API
    leads_quality_data: list of {campaign_id, lead_state, count} from bot DB
    """
    campaigns_str = json.dumps(campaigns_data, ensure_ascii=False)
    leads_str = json.dumps(leads_quality_data, ensure_ascii=False)

    # ── Step 1: Monitor ────────────────────────────────────────────────────────
    events.emit("agent_start", "MONITOR_PERFORMANCE", "meta_ads",
                message="Analisando métricas das campanhas...")

    monitor = monitor_performance_agent()
    task_monitor = Task(
        description=(
            f"Analise as métricas das campanhas ativas e identifique alertas.\n\n"
            f"Dados das campanhas:\n{campaigns_str}\n\n"
            "Responda em JSON:\n"
            '{"campanhas": [{"id": "...", "nome": "...", "status": "ok|alerta|critico", '
            '"alertas": ["..."], "cpl": 0.0, "ctr": 0.0, "frequencia": 0.0}], '
            '"resumo": "..."}'
        ),
        expected_output="JSON com status de cada campanha e alertas",
        agent=monitor,
    )
    crew1 = Crew(agents=[monitor], tasks=[task_monitor], process=Process.sequential, verbose=False)
    raw_monitor = str(crew1.kickoff())
    monitor_data = _extract_json(raw_monitor)

    events.emit("agent_done", "MONITOR_PERFORMANCE", "meta_ads",
                alerts=len([c for c in monitor_data.get("campanhas", []) if c.get("status") != "ok"]))

    # ── Step 2: Lead Quality Analysis ─────────────────────────────────────────
    events.emit("agent_start", "ANALISTA_LEADS", "meta_ads",
                message="Calculando custo por lead qualificado...")

    analista = analista_leads_agent()
    task_analise = Task(
        description=(
            f"Calcule o CPLQ (Custo por Lead Qualificado) de cada campanha.\n\n"
            f"Métricas das campanhas:\n{raw_monitor}\n\n"
            f"Qualidade de leads por campanha:\n{leads_str}\n\n"
            "Responda em JSON:\n"
            '[{"campanha_id": "...", "nome": "...", "cpl": 0.0, "taxa_quente": 0.0, '
            '"cplq": 0.0, "recomendacao": "manter|otimizar|pausar"}]'
        ),
        expected_output="JSON com ranking de campanhas por CPLQ",
        agent=analista,
    )
    crew2 = Crew(agents=[analista], tasks=[task_analise], process=Process.sequential, verbose=False)
    raw_analise = str(crew2.kickoff())
    analise_data = _extract_json(raw_analise)

    events.emit("agent_done", "ANALISTA_LEADS", "meta_ads",
                campaigns_analyzed=len(analise_data) if isinstance(analise_data, list) else 0)

    # ── Step 3: Budget Optimization ───────────────────────────────────────────
    events.emit("agent_start", "OTIMIZADOR_ORCAMENTO", "meta_ads",
                message="Calculando redistribuição de budget...")

    otimizador = otimizador_orcamento_agent()
    task_otimizacao = Task(
        description=(
            f"Baseado na análise de qualidade, proponha mudanças de budget.\n\n"
            f"Análise de campanhas:\n{raw_analise}\n\n"
            "Responda em JSON:\n"
            '[{"campanha_id": "...", "acao": "pausar|aumentar|reduzir|manter", '
            '"budget_atual": 0.0, "budget_novo": 0.0, "motivo": "...", '
            '"requer_aprovacao": false}]'
        ),
        expected_output="JSON com lista de ações de budget",
        agent=otimizador,
    )
    crew3 = Crew(agents=[otimizador], tasks=[task_otimizacao], process=Process.sequential, verbose=False)
    raw_otimizacao = str(crew3.kickoff())
    acoes = _extract_json(raw_otimizacao) or []
    if not isinstance(acoes, list):
        acoes = []

    events.emit("agent_done", "OTIMIZADOR_ORCAMENTO", "meta_ads",
                actions=len(acoes))

    # ── Step 4: New creatives for saturated campaigns ─────────────────────────
    saturated = [c for c in monitor_data.get("campanhas", []) if c.get("frequencia", 0) > 2.5]
    new_creatives = []

    if saturated:
        events.emit("agent_start", "REDATOR_CRIATIVOS", "meta_ads",
                    message=f"Criando novos criativos para {len(saturated)} campanha(s) saturada(s)...")

        redator = redator_criativos_agent()
        task_criativos = Task(
            description=(
                f"Crie novos textos de anúncios para as campanhas com criativo saturado.\n\n"
                f"Campanhas saturadas:\n{json.dumps(saturated, ensure_ascii=False)}\n\n"
                "Para cada campanha, responda em JSON:\n"
                '[{"campanha_id": "...", "textos_principais": ["...", "...", "..."], '
                '"titulos": ["...", "..."], "cta": "..."}]'
            ),
            expected_output="JSON com novos criativos por campanha",
            agent=redator,
        )
        crew4 = Crew(agents=[redator], tasks=[task_criativos], process=Process.sequential, verbose=False)
        raw_criativos = str(crew4.kickoff())
        new_creatives = _extract_json(raw_criativos) or []
        if not isinstance(new_creatives, list):
            new_creatives = []

        events.emit("agent_done", "REDATOR_CRIATIVOS", "meta_ads",
                    creatives_count=len(new_creatives))

    # ── Step 5: Controller — compile report ───────────────────────────────────
    events.emit("agent_start", "CONTROLADOR_CAMPANHAS", "meta_ads",
                message="Compilando relatório e separando ações...")

    auto_actions = [a for a in acoes if not a.get("requer_aprovacao")]
    pending_actions = [a for a in acoes if a.get("requer_aprovacao")]

    controlador = controlador_campanhas_agent()
    task_controle = Task(
        description=(
            f"Compile o relatório final de ações executadas e pendentes.\n\n"
            f"Ações automáticas: {json.dumps(auto_actions, ensure_ascii=False)}\n"
            f"Ações pendentes de aprovação: {json.dumps(pending_actions, ensure_ascii=False)}\n"
            f"Novos criativos gerados: {len(new_creatives)}\n\n"
            "Escreva um resumo executivo em 3 linhas do que foi feito e o que precisa de aprovação."
        ),
        expected_output="Resumo executivo em texto",
        agent=controlador,
    )
    crew5 = Crew(agents=[controlador], tasks=[task_controle], process=Process.sequential, verbose=False)
    summary = str(crew5.kickoff()).strip()

    events.emit("agent_done", "CONTROLADOR_CAMPANHAS", "meta_ads",
                auto_executed=len(auto_actions),
                pending_approval=len(pending_actions),
                summary=summary[:100])

    return AdsReport(
        actions_executed=auto_actions,
        actions_pending=pending_actions,
        new_creatives=new_creatives,
        summary=summary,
    )
