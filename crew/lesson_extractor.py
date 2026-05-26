"""
Background task: after a conversation reaches a terminal state,
uses the LLM to extract a reusable lesson and saves it to agent_memory.
"""
import logging
import re
from crewai import Agent, Crew, Process, Task
from config import llm_smart
from storage.agent_memory import memory_manager
import events

logger = logging.getLogger(__name__)

OUTCOME_LABELS = {
    "FECHADO": "pedido fechado — cliente confirmou orçamento",
    "FRIO": "cliente sem interesse — descartado",
    "HUMANO": "situação complexa — precisou de atendimento humano",
}


def _extractor_agent() -> Agent:
    return Agent(
        role="Extrator de Lições",
        goal="Analisar uma conversa e extrair uma lição concisa que outros agentes podem usar no futuro.",
        backstory=(
            "Você aprende com cada conversa e registra padrões que ajudarão os agentes a "
            "tomar decisões melhores no futuro. Suas lições são curtas (1-2 linhas), "
            "específicas e acionáveis. Focam em sinais que indicaram o outcome."
        ),
        verbose=False,
        allow_delegation=False,
        llm=llm_smart(),
    )


def extract_and_save(
    phone: str,
    outcome: str,
    history: list[dict],
    lead_data: dict,
    module: str = "whatsapp",
):
    """Runs in a thread — call via asyncio.to_thread."""
    if outcome not in ("FECHADO", "FRIO", "HUMANO"):
        return

    outcome_label = OUTCOME_LABELS.get(outcome, outcome)
    history_str = "\n".join(
        f"{'Lead' if m['role'] == 'user' else 'Bot'}: {m['content']}"
        for m in history[-12:]
    )
    lead_str = str(lead_data) if lead_data else "dados não coletados"

    agent = _extractor_agent()
    task = Task(
        description=(
            f"Analise esta conversa que resultou em: {outcome_label}\n\n"
            f"Dados do lead: {lead_str}\n\n"
            f"Histórico:\n{history_str}\n\n"
            "Extraia UMA lição no formato:\n"
            '{"lesson": "frase curta descrevendo o padrão", "tags": ["tag1", "tag2", "tag3"]}\n\n'
            "Tags devem ser: tipo_conteudo, uso, urgencia, sinais de linguagem, etc.\n"
            "Exemplos de lição:\n"
            '- "Cliente que envia referências logo na primeira mensagem → fecha mais rápido"\n'
            '- "Lead que diz \'só quero saber o preço\' sem descrever o pedido → FRIO"\n'
            '- "Cliente com uso comercial que pergunta sobre pacotes → aumentar volume do orçamento"'
        ),
        expected_output='{"lesson": "...", "tags": ["...", "..."]}',
        agent=agent,
    )

    crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
    raw = str(crew.kickoff())

    try:
        cleaned = re.sub(r"```(?:json)?", "", raw).strip().rstrip("`").strip()
        import json
        data = json.loads(cleaned)
        lesson = data.get("lesson", "").strip()
        tags = data.get("tags", [])
        if not lesson:
            return

        mem = memory_manager.save_lesson(lesson, outcome, module, tags)

        # Notify frontend
        events.emit(
            "memory_saved", "SISTEMA", module,
            memory_id=mem.id,
            lesson=lesson,
            outcome=outcome,
            tags=tags,
        )
        logger.info("Lesson saved for %s (%s): %s", phone, outcome, lesson)

    except Exception as exc:
        logger.error("Lesson extraction failed for %s: %s | raw: %s", phone, exc, raw[:200])
