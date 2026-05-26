import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional
from crewai import Crew, Process
from .agents import (
    triador_agent,
    recepcionista_agent,
    briefista_agent,
    orcamentista_agent,
    prompt_engineer_agent,
    negociador_agent,
    fechador_agent,
)
from .tasks import triage_task, response_task, prompt_task, negotiation_task
from storage.agent_memory import memory_manager
import events

logger = logging.getLogger(__name__)


@dataclass
class CrewResult:
    response: str
    new_state: str
    lead_data: dict
    next_agent: str
    reasoning: str


def _format_history(history: list[dict]) -> str:
    if not history:
        return "(sem histórico — primeira mensagem)"
    lines = []
    for msg in history:
        role = "Cliente" if msg["role"] == "user" else "Bot"
        lines.append(f"{role}: {msg['content']}")
    return "\n".join(lines)


def _extract_json(raw: str) -> dict:
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().rstrip("`").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if match:
            return json.loads(match.group())
        raise


def _build_responder(next_agent_key: str, is_first_client: bool = False):
    if next_agent_key == "RECEPCIONISTA":
        return recepcionista_agent()
    if next_agent_key == "BRIEFISTA":
        return briefista_agent()
    if next_agent_key == "ORCAMENTISTA":
        return orcamentista_agent(primeiro_servico=is_first_client)
    if next_agent_key == "NEGOCIADOR":
        return negociador_agent()
    if next_agent_key == "FECHADOR":
        return fechador_agent()
    # fallback — assume cliente precisa de briefing
    return briefista_agent()


def run_prompt_generation(briefing: dict) -> str:
    """
    Gera o prompt otimizado para o Magnific com base no briefing.
    Retorna o prompt em inglês como string.
    Chamado em asyncio.to_thread() pelo main.py.
    """
    agent = prompt_engineer_agent()
    task = prompt_task(agent, briefing)
    crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
    result = crew.kickoff()
    return str(result).strip()


def run_negotiation_crew(
    phone: str,
    history: list[dict],
    preview_sent: bool,
    is_first_client: bool,
) -> CrewResult:
    """
    Roda o agente negociador após o envio da prévia Magnific.
    Retorna CrewResult com a mensagem de negociação.
    """
    history_str = _format_history(history)
    agent = negociador_agent()
    task = negotiation_task(agent, history_str, preview_sent, is_first_client)
    crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
    result = crew.kickoff()

    events.emit("agent_done", "NEGOCIADOR", "whatsapp",
                phone=phone, state="NEGOCIACAO")

    return CrewResult(
        response=str(result).strip(),
        new_state="NEGOCIACAO",
        lead_data={},
        next_agent="NEGOCIADOR",
        reasoning="prévia enviada — negociando fechamento",
    )


def run_crew(
    phone: str,
    new_message: str,
    history: list[dict],
    current_state: str,
    is_first_client: bool = True,
) -> CrewResult:
    history_str = _format_history(history)

    # ── Fetch relevant memories ────────────────────────────────────────────────
    keywords = [w for w in new_message.lower().split() if len(w) > 3]
    relevant_memories = memory_manager.get_relevant(keywords, module="whatsapp")
    memory_context = memory_manager.format_for_agent(relevant_memories)
    if memory_context:
        events.emit("memory_used", "TRIADOR", "whatsapp",
                    phone=phone, count=len(relevant_memories))

    # ── Round 1: Triage ────────────────────────────────────────────────────────
    events.emit("agent_start", "TRIADOR", "whatsapp", phone=phone, message="Analisando mensagem...")

    triador = triador_agent()
    t_task = triage_task(triador, history_str, new_message, current_state, memory_context)
    triage_crew = Crew(agents=[triador], tasks=[t_task], process=Process.sequential, verbose=False)
    triage_output = triage_crew.kickoff()
    raw_triage = str(triage_output)

    logger.info("Triage output for %s: %s", phone, raw_triage)

    try:
        triage_data = _extract_json(raw_triage)
    except Exception as exc:
        logger.error("Triage JSON parse error: %s | raw: %s", exc, raw_triage)
        triage_data = {
            "next_agent": "BRIEFISTA",
            "new_state": current_state,
            "lead_data": {},
            "reasoning": "parse error — fallback",
        }

    next_agent_key = triage_data.get("next_agent", "BRIEFISTA").upper()
    new_state = triage_data.get("new_state", current_state)
    lead_data = triage_data.get("lead_data", {})
    reasoning = triage_data.get("reasoning", "")

    events.emit(
        "agent_done", "TRIADOR", "whatsapp",
        phone=phone,
        next_agent=next_agent_key,
        new_state=new_state,
        reasoning=reasoning,
    )

    # PRODUCAO: sinaliza para o main.py rodar o pipeline Magnific
    if new_state == "PRODUCAO":
        events.emit("state_change", "PRODUCAO", "whatsapp", phone=phone, state="PRODUCAO")
        return CrewResult(response="", new_state="PRODUCAO", lead_data=lead_data,
                          next_agent="PRODUCAO", reasoning=reasoning)

    if new_state in ("HUMANO", "FRIO"):
        events.emit("state_change", next_agent_key, "whatsapp", phone=phone, state=new_state)
        return CrewResult(response="", new_state=new_state, lead_data=lead_data,
                          next_agent=next_agent_key, reasoning=reasoning)

    # Se o pedido está sendo fechado pelo primeiro cliente, marcar no lead_data
    if new_state == "FECHADO" and is_first_client:
        lead_data["primeiro_servico_feito"] = True
        lead_data["primeiro_servico_gratis"] = True

    # ── Round 2: Response ──────────────────────────────────────────────────────
    events.emit("agent_start", next_agent_key, "whatsapp", phone=phone, message="Redigindo resposta...")

    responder = _build_responder(next_agent_key, is_first_client=is_first_client)
    r_task = response_task(responder, history_str, new_message, raw_triage, is_first_client=is_first_client)
    response_crew = Crew(agents=[responder], tasks=[r_task], process=Process.sequential, verbose=False)
    response_output = response_crew.kickoff()
    response_text = str(response_output).strip()

    events.emit(
        "agent_done", next_agent_key, "whatsapp",
        phone=phone,
        response=response_text[:120],
        state=new_state,
    )

    return CrewResult(
        response=response_text,
        new_state=new_state,
        lead_data=lead_data,
        next_agent=next_agent_key,
        reasoning=reasoning,
    )
