# -*- coding: utf-8 -*-
"""
Pipeline CrewAI: processa mensagens WhatsApp através dos agentes
Fluxo: Mensagem → Transcrição (se áudio) → Triador → Agente → Resposta
"""

import os
import json
import logging
import httpx
from datetime import datetime
from pathlib import Path

from crewai import Crew, Process
from .agents import (
    triador_agent, recepcionista_agent, briefista_agent,
    orcamentista_agent, prompt_engineer_agent,
    negociador_agent, fechador_agent
)
from .tasks import (
    triage_task, response_task, prompt_task, negotiation_task
)
from board.models import Conversation, Card

logger = logging.getLogger(__name__)

# ── Configurações ─────────────────────────────────────────────────────────────
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ZAPI_CLIENT_TOKEN = os.getenv("ZAPI_CLIENT_TOKEN", "")
ZAPI_INSTANCE_ID = os.getenv("ZAPI_INSTANCE_ID", "")
WHATSAPP_NUMBER = os.getenv("WHATSAPP_NUMBER", "5511975637189")


# ── Transcrição de Áudio ──────────────────────────────────────────────────────
async def transcribe_audio(audio_url: str) -> str:
    """
    Transcreve áudio usando OpenAI Whisper

    Docs: https://platform.openai.com/docs/guides/speech-to-text
    """
    try:
        logger.info(f"[WHISPER] Transcrevendo: {audio_url[:50]}...")

        # Baixa o arquivo de áudio
        async with httpx.AsyncClient() as client:
            response = await client.get(audio_url, timeout=30.0)
            audio_data = response.content

        # Envia para OpenAI Whisper
        # Nota: Whisper API requer arquivo multipart
        async with httpx.AsyncClient() as client:
            files = {"file": ("audio.mp3", audio_data, "audio/mpeg")}
            data = {"model": "whisper-1", "language": "pt"}
            headers = {"Authorization": f"Bearer {OPENAI_API_KEY}"}

            response = await client.post(
                "https://api.openai.com/v1/audio/transcriptions",
                files=files,
                data=data,
                headers=headers,
                timeout=60.0
            )

            if response.status_code == 200:
                transcript = response.json().get("text", "")
                logger.info(f"[WHISPER] Sucesso: {transcript[:50]}...")
                return transcript
            else:
                logger.error(f"[WHISPER] Erro: {response.text}")
                return f"[Áudio não transcrito: {response.status_code}]"

    except Exception as e:
        logger.error(f"[WHISPER ERROR] {str(e)}", exc_info=True)
        return "[Erro ao transcrever áudio]"


# ── Gerenciamento de Histórico ────────────────────────────────────────────────
async def get_conversation_history(phone: str) -> list:
    """Busca histórico de conversa do cliente (lista de linhas 'ROLE: texto')."""
    try:
        history = Conversation.get_history(phone, limit=20)
        return [
            f"{msg.get('role', 'cliente').upper()}: {msg.get('message', '')}"
            for msg in history
        ]
    except Exception as e:
        logger.error(f"[HISTORY ERROR] {str(e)}")
        return []


async def save_conversation(phone: str, message: str, role: str = "cliente",
                            state: str = "INICIANDO"):
    """Salva mensagem no histórico de conversa (tabela conversations)."""
    try:
        Conversation.save_message(phone=phone, message=message,
                                  role=role, state=state)
        logger.info(f"[HISTORY] Salvo: {phone} ({role})")
    except Exception as e:
        logger.error(f"[SAVE ERROR] {str(e)}")


def _parse_llm_json(raw) -> dict:
    """Extrai um objeto JSON de uma resposta de LLM (tolera ```json e texto extra)."""
    import re
    text = str(raw).strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except Exception:
                pass
    return {}


# ── Pipeline Principal ────────────────────────────────────────────────────────
async def process_whatsapp_message(wa_message) -> str:
    """
    Processa uma mensagem de WhatsApp através do pipeline CrewAI

    Fluxo:
    1. Transcrever áudio (se necessário)
    2. Buscar histórico
    3. TRIADOR decide qual agente
    4. Agente processa
    5. Resposta enviada
    6. Atualiza board
    """

    phone = wa_message.phone
    logger.info(f"\n{'='*70}")
    logger.info(f"[PIPELINE] Iniciando para {phone}")
    logger.info(f"{'='*70}")

    try:
        # ── 1. Transcrever áudio se necessário ──
        if wa_message.is_audio:
            logger.info("[PIPELINE] Detectado áudio, transcrevendo...")
            text = await transcribe_audio(wa_message.media_url)
        else:
            text = wa_message.text or ""

        if not text:
            logger.warning(f"[PIPELINE] Mensagem vazia para {phone}")
            return "[Mensagem vazia]"

        logger.info(f"[PIPELINE] Mensagem: {text[:100]}...")

        # ── 2. Buscar histórico ──
        history = await get_conversation_history(phone)
        history_str = "\n".join(history) if history else "[Novo cliente]"

        logger.info(f"[PIPELINE] Histórico: {len(history)} mensagens")

        # ── 3. TRIADOR: decide qual agente ──
        logger.info("[TRIADOR] Analisando conversa...")

        triador = triador_agent()
        triage = triage_task(triador, history_str, text, "INICIANDO")

        crew_triage = Crew(
            agents=[triador],
            tasks=[triage],
            process=Process.sequential,
            verbose=True
        )

        triage_result = crew_triage.kickoff(inputs={})
        logger.info(f"[TRIADOR] Resultado: {str(triage_result)[:100]}...")

        # Parse JSON response from triador (tolerante a markdown/texto extra)
        triage_data = _parse_llm_json(triage_result)
        if triage_data:
            next_agent_name = triage_data.get("next_agent", "RECEPCIONISTA")
            new_state = triage_data.get("new_state", "INICIANDO")
            lead_data = triage_data.get("lead_data", {})
        else:
            logger.warning("[TRIADOR] Erro ao parsear resposta, usando padrão")
            triage_data = {}
            next_agent_name = "RECEPCIONISTA"
            new_state = "INICIANDO"
            lead_data = {}

        # ── 4. Selecionar agente correto ──
        agents_map = {
            "RECEPCIONISTA": recepcionista_agent(),
            "BRIEFISTA": briefista_agent(),
            "ORCAMENTISTA": orcamentista_agent(),
            "PROMPT_ENGINEER": prompt_engineer_agent(),
            "NEGOCIADOR": negociador_agent(),
            "FECHADOR": fechador_agent(),
        }

        selected_agent = agents_map.get(next_agent_name, recepcionista_agent())
        logger.info(f"[AGENTE] Selecionado: {next_agent_name}")

        # ── 5. Agente processa ──
        response = response_task(selected_agent, history_str, text, json.dumps(triage_data))

        crew_response = Crew(
            agents=[selected_agent],
            tasks=[response],
            process=Process.sequential,
            verbose=True
        )

        agent_response = crew_response.kickoff(inputs={})
        final_response = str(agent_response)

        logger.info(f"[AGENTE] Resposta: {final_response[:100]}...")

        # ── 6. Salvar conversa ──
        await save_conversation(phone, text, "cliente", new_state)
        await save_conversation(phone, final_response, "agente", new_state)

        # ── 7. Atualizar board se necessário ──
        if new_state in ["ORCAMENTO", "PRODUCAO", "NEGOCIACAO", "FECHADO"]:
            logger.info(f"[BOARD] Atualizando para estado: {new_state}")
            await update_board_from_pipeline(phone, lead_data, new_state)

        logger.info(f"[PIPELINE] Sucesso para {phone}")
        logger.info(f"{'='*70}\n")

        return final_response

    except Exception as e:
        logger.error(f"[PIPELINE ERROR] {str(e)}", exc_info=True)
        error_msg = f"Desculpa, ocorreu um erro. Tenta de novo em um momento!"
        await save_conversation(phone, error_msg, "agente_error")
        return error_msg


# ── Atualizar Board ───────────────────────────────────────────────────────────
async def update_board_from_pipeline(phone: str, lead_data: dict, state: str):
    """Cria ou atualiza card no board conforme pipeline avança"""
    try:
        # Buscar card existente
        existing_card = Card.get_by_phone(phone)

        if existing_card:
            # Atualizar existente
            logger.info(f"[BOARD] Atualizando card #{existing_card['id']}")
            Card.update_status(existing_card['id'], state.lower())
        else:
            # Criar novo
            if state == "ORCAMENTO" or state == "PRODUCAO":
                prompt = lead_data.get("descricao", "Prompt não disponível")
                ref_url = lead_data.get("imagem_ref", "")
                cliente_nome = lead_data.get("cliente_nome", "Cliente")

                logger.info(f"[BOARD] Criando novo card para {phone}")
                Card.create(
                    phone=phone,
                    cliente_nome=cliente_nome,
                    imagem_ref=ref_url,
                    prompt=prompt
                )

    except Exception as e:
        logger.error(f"[BOARD ERROR] {str(e)}")


# ── Enviar mensagem para cliente ──────────────────────────────────────────────
async def send_whatsapp_message(phone: str, message: str) -> bool:
    """
    Envia mensagem de texto via Z-API.

    Usa o cliente oficial (integrations.zapi.ZAPIClient), que aplica o
    endpoint correto (/send-text) e o header Client-Token.
    """
    try:
        from integrations.zapi import ZAPIClient
        return await ZAPIClient().send_text(phone, message)
    except Exception as e:
        logger.error(f"[ZAPI ERROR] {str(e)}", exc_info=True)
        return False


if __name__ == "__main__":
    import asyncio

    # Teste
    async def test():
        from webhook.app import WhatsAppMessage
        msg = WhatsAppMessage(phone="5511987654321", text="Oi, quero fazer uma foto")
        response = await process_whatsapp_message(msg)
        print(f"Resposta: {response}")

    asyncio.run(test())
