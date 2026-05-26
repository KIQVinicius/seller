import json
import logging
import re
from dataclasses import dataclass
from typing import Optional
from crewai import Crew, Process, Task
from .agents import (
    analista_perfil_agent,
    redator_email_agent,
    revisor_tom_agent,
    estrategista_sequencia_agent,
)
import events

logger = logging.getLogger(__name__)


@dataclass
class EmailSequence:
    company_name: str
    target_email: str
    emails: list[dict]   # [{dia, assunto, corpo}]
    profile_analysis: dict


def _extract_json(raw: str) -> dict | list:
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().rstrip("`").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"[\[{].*[\]}]", cleaned, re.DOTALL)
        if match:
            return json.loads(match.group())
        raise


def run_email_crew(company_data: dict, target_email: str) -> Optional[EmailSequence]:
    """
    company_data: dict from CNPJ lookup + optional extra fields
    target_email: email address of the decision maker
    """
    company_name = company_data.get("nome_fantasia") or company_data.get("razao_social", "a empresa")
    context = json.dumps(company_data, ensure_ascii=False)

    # ── Step 1: Profile Analysis ───────────────────────────────────────────────
    events.emit("agent_start", "ANALISTA_PERFIL", "email",
                company=company_name, message="Analisando perfil da empresa...")

    analista = analista_perfil_agent()
    task_analise = Task(
        description=(
            f"Analise os dados desta empresa e identifique a dor mais provável, "
            f"o ERP mais comum no setor e o melhor ângulo de abordagem por email.\n\n"
            f"Dados da empresa:\n{context}\n\n"
            "Responda APENAS em JSON:\n"
            '{"dor_principal": "...", "erp_provavel": "...", "angulo_email": "...", '
            '"cargo_alvo": "dono/diretor financeiro/etc"}'
        ),
        expected_output="JSON com dor_principal, erp_provavel, angulo_email, cargo_alvo",
        agent=analista,
    )
    crew1 = Crew(agents=[analista], tasks=[task_analise], process=Process.sequential, verbose=False)
    raw_analysis = str(crew1.kickoff())

    try:
        profile = _extract_json(raw_analysis)
    except Exception:
        profile = {"dor_principal": "relatórios desatualizados", "erp_provavel": "Totvs/Sankhya",
                   "angulo_email": "visão em tempo real", "cargo_alvo": "dono"}

    events.emit("agent_done", "ANALISTA_PERFIL", "email",
                company=company_name, profile=profile)

    # ── Step 2: Write email 1 ─────────────────────────────────────────────────
    events.emit("agent_start", "REDATOR_EMAIL", "email",
                company=company_name, message="Redigindo email personalizado...")

    redator = redator_email_agent()
    task_redacao = Task(
        description=(
            f"Escreva o primeiro email frio para o {profile.get('cargo_alvo', 'dono')} "
            f"da empresa {company_name}.\n\n"
            f"Perfil da empresa: {context}\n"
            f"Análise: {json.dumps(profile, ensure_ascii=False)}\n\n"
            "Escreva APENAS o email (assunto e corpo), sem explicações adicionais."
        ),
        expected_output="Assunto: [linha]\n\n[corpo do email]",
        agent=redator,
    )
    crew2 = Crew(agents=[redator], tasks=[task_redacao], process=Process.sequential, verbose=False)
    raw_email1 = str(crew2.kickoff()).strip()

    events.emit("agent_done", "REDATOR_EMAIL", "email",
                company=company_name, preview=raw_email1[:80])

    # ── Step 3: Review ────────────────────────────────────────────────────────
    events.emit("agent_start", "REVISOR_TOM", "email",
                company=company_name, message="Revisando tom e qualidade...")

    revisor = revisor_tom_agent()
    task_revisao = Task(
        description=(
            f"Revise este email frio e verifique todos os critérios de qualidade.\n\n"
            f"Email a revisar:\n{raw_email1}\n\n"
            "Se aprovado: retorne apenas o email final.\n"
            "Se reprovado: retorne 'REPROVADO: [motivo]' e o email corrigido."
        ),
        expected_output="Email aprovado ou REPROVADO: [motivo] + versão corrigida",
        agent=revisor,
    )
    crew3 = Crew(agents=[revisor], tasks=[task_revisao], process=Process.sequential, verbose=False)
    reviewed_email = str(crew3.kickoff()).strip()
    if reviewed_email.startswith("REPROVADO"):
        lines = reviewed_email.split("\n", 2)
        reviewed_email = lines[-1].strip() if len(lines) > 1 else raw_email1

    events.emit("agent_done", "REVISOR_TOM", "email",
                company=company_name, approved=True)

    # ── Step 4: Sequence ──────────────────────────────────────────────────────
    events.emit("agent_start", "ESTRATEGISTA_SEQUENCIA", "email",
                company=company_name, message="Montando sequência de follow-ups...")

    estrategista = estrategista_sequencia_agent()
    task_sequencia = Task(
        description=(
            f"Crie a sequência completa de 3 emails para {company_name}.\n\n"
            f"Email 1 já escrito:\n{reviewed_email}\n\n"
            f"Perfil: {json.dumps(profile, ensure_ascii=False)}\n"
            f"Dados da empresa: {context}\n\n"
            "Responda em JSON:\n"
            '[{"dia": 0, "assunto": "...", "corpo": "..."},'
            '{"dia": 4, "assunto": "...", "corpo": "..."},'
            '{"dia": 9, "assunto": "...", "corpo": "..."}]'
        ),
        expected_output="JSON com lista de 3 emails [{dia, assunto, corpo}]",
        agent=estrategista,
    )
    crew4 = Crew(agents=[estrategista], tasks=[task_sequencia], process=Process.sequential, verbose=False)
    raw_sequence = str(crew4.kickoff())

    try:
        email_list = _extract_json(raw_sequence)
        if not isinstance(email_list, list):
            raise ValueError("not a list")
    except Exception:
        subject_line = reviewed_email.split("\n")[0].replace("Assunto:", "").strip()
        email_list = [{"dia": 0, "assunto": subject_line, "corpo": reviewed_email}]

    events.emit("agent_done", "ESTRATEGISTA_SEQUENCIA", "email",
                company=company_name, emails_count=len(email_list))

    return EmailSequence(
        company_name=company_name,
        target_email=target_email,
        emails=email_list,
        profile_analysis=profile,
    )
