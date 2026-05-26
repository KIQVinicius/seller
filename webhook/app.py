# -*- coding: utf-8 -*-
"""
Webhook server — recebe mensagens do WhatsApp via Z-API, processa pelo
pipeline de agentes e responde automaticamente pelo WhatsApp.

Fluxo:
    Z-API  →  POST /webhook/messages  →  pipeline  →  Z-API send-text  →  cliente
"""

import os
import sys
import time
import asyncio
import logging
from pathlib import Path
from datetime import datetime
from collections import OrderedDict

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# ── Path ───────────────────────────────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).parent.parent))

# ── Variáveis de ambiente (.env) ───────────────────────────────────────────
from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

# ── Logging (definido ANTES de qualquer uso) ───────────────────────────────
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("webhook")

# ── Pipeline: tenta CrewAI completo, cai para o simplificado ───────────────
try:
    from crew.pipeline import process_whatsapp_message
    PIPELINE_MODE = "crewai"
    logger.info("[WEBHOOK] Pipeline CrewAI carregado")
except Exception as e:  # ImportError ou erro de dependência
    from crew.pipeline_simple import process_whatsapp_message
    PIPELINE_MODE = "simple"
    logger.warning(f"[WEBHOOK] CrewAI indisponível ({e}); usando pipeline simplificado")

from integrations.zapi import ZAPIClient
from board.models import Conversation, FollowUp

app = FastAPI(title="ImagenAI Webhook")
zapi = ZAPIClient()

ZAPI_CONFIGURED = bool(zapi.instance_id and zapi.instance_token)
if not ZAPI_CONFIGURED:
    logger.warning("[WEBHOOK] Z-API sem credenciais — respostas NÃO serão enviadas. "
                   "Preencha ZAPI_INSTANCE_ID / ZAPI_INSTANCE_TOKEN / ZAPI_CLIENT_TOKEN no .env")


# ── Follow-up de conversas abandonadas ────────────────────────────────────────
FOLLOWUP_ENABLED        = os.getenv("FOLLOWUP_ENABLED", "true").lower() == "true"
FOLLOWUP_IDLE_HOURS     = float(os.getenv("FOLLOWUP_IDLE_HOURS", "2"))    # horas sem resposta
FOLLOWUP_MAX_ATTEMPTS   = int(os.getenv("FOLLOWUP_MAX_ATTEMPTS", "2"))    # máx tentativas por fase
FOLLOWUP_CHECK_INTERVAL = int(os.getenv("FOLLOWUP_CHECK_INTERVAL", "3600"))  # seg entre varreduras


async def _followup_loop():
    """Loop em background: verifica e envia follow-ups periodicamente."""
    await asyncio.sleep(30)  # aguarda o servidor estabilizar antes da primeira varredura
    while True:
        try:
            await _send_followups()
        except Exception as e:
            logger.error(f"[FOLLOWUP] Erro na varredura: {e}", exc_info=True)
        await asyncio.sleep(FOLLOWUP_CHECK_INTERVAL)


async def _send_followups():
    """Verifica conversas paradas e envia mensagem de reativação."""
    if not ZAPI_CONFIGURED:
        return

    stalled = FollowUp.get_stalled_conversations(
        idle_hours=FOLLOWUP_IDLE_HOURS,
        max_attempts=FOLLOWUP_MAX_ATTEMPTS,
    )

    if not stalled:
        logger.debug("[FOLLOWUP] Nenhuma conversa para reativar")
        return

    logger.info(f"[FOLLOWUP] {len(stalled)} conversa(s) parada(s) encontrada(s)")

    for conv in stalled:
        phone    = conv["phone"]
        state    = conv["state"]
        nome     = conv.get("nome", "")
        attempt  = (conv.get("followup_count") or 0) + 1

        # Estado mudou desde o último follow-up → reseta contagem
        if conv.get("followup_state") and conv["followup_state"] != state:
            attempt = 1

        msg = FollowUp.build_message(state, nome, attempt)
        if not msg:
            continue

        logger.info(f"[FOLLOWUP] {phone} ({state}) tentativa {attempt} — enviando reativação")
        sent = await zapi.send_with_typing(phone, msg, delay_ms=1000)

        if sent:
            FollowUp.record(phone, state)
            Conversation.save_message(
                phone=phone, message=msg, role="agente", state=state,
                metadata={"followup": True, "attempt": attempt}
            )
            logger.info(f"[FOLLOWUP] Reativação enviada para {phone}")
            # Se atingiu o limite de follow-ups em BRIEFING/ORCAMENTO → registra perda no A/B
            if attempt >= FOLLOWUP_MAX_ATTEMPTS and state in ("BRIEFING", "ORCAMENTO"):
                try:
                    from board.models import ABTest as _ABTest
                    _ABTest.record_outcome(phone, "lost")
                    logger.debug(f"[AB] Perda registrada para {phone} (follow-up esgotado em {state})")
                except Exception:
                    pass
        else:
            logger.warning(f"[FOLLOWUP] Falha ao enviar para {phone}")


# ── Debounce (aguarda X segundos antes de processar) ─────────────────────────
# Acumula mensagens do mesmo telefone e só processa quando o cliente parar de
# enviar por DEBOUNCE_SECONDS segundos — combina tudo numa mensagem única.
DEBOUNCE_SECONDS = int(os.getenv("DEBOUNCE_SECONDS", "10"))

_phone_buffers: dict[str, list] = {}   # phone → [WhatsAppMessage, ...]
_phone_timers:  dict[str, asyncio.Task] = {}  # phone → Task pendente


def _combine_messages(messages: list) -> "WhatsAppMessage":
    """Mescla uma lista de mensagens do mesmo cliente em uma única."""
    if len(messages) == 1:
        return messages[0]

    base = messages[-1]          # metadados da mensagem mais recente
    texts: list[str] = []
    media_url = None
    media_type = "text"

    for m in messages:
        # Prioriza imagem (última recebida)
        if getattr(m, "media_type", None) == "image" and m.media_url:
            media_url = m.media_url
            media_type = "image"
        t = (m.text or "").strip()
        if t:
            texts.append(t)

    combined_text = "\n".join(texts)

    return WhatsAppMessage(
        phone=base.phone,
        text=combined_text or base.text,
        media_url=media_url or base.media_url,
        media_type=media_type if media_url else ("text" if combined_text else base.media_type),
        is_audio=base.is_audio,
        sender_name=base.sender_name,
        message_id=base.message_id,
    )


async def _flush_buffer(phone: str) -> None:
    """Timer do debounce: aguarda e, se não cancelado, processa o buffer."""
    try:
        await asyncio.sleep(DEBOUNCE_SECONDS)
    except asyncio.CancelledError:
        return  # nova mensagem chegou antes — descarta esta tentativa

    messages = _phone_buffers.pop(phone, [])
    _phone_timers.pop(phone, None)

    if not messages:
        return

    n = len(messages)
    if n > 1:
        logger.info(f"[DEBOUNCE] {phone} — combinando {n} mensagem(ns) em uma")
    combined = _combine_messages(messages)
    await handle_message(combined)


def _schedule_flush(phone: str, message: "WhatsAppMessage") -> None:
    """Adiciona mensagem ao buffer e (re)inicia o timer de debounce."""
    _phone_buffers.setdefault(phone, []).append(message)

    # Cancela o timer anterior (se existir)
    prev = _phone_timers.get(phone)
    if prev and not prev.done():
        prev.cancel()

    n = len(_phone_buffers[phone])
    logger.info(f"[DEBOUNCE] {phone} — {n} msg(s) no buffer, aguardando {DEBOUNCE_SECONDS}s")
    _phone_timers[phone] = asyncio.create_task(_flush_buffer(phone))


# ── Deduplicação de mensagens ──────────────────────────────────────────────
# Z-API às vezes entrega o mesmo webhook 2x — cache de IDs evita resposta dupla
_processed_ids: OrderedDict[str, float] = OrderedDict()
_DEDUP_TTL   = 60    # segundos para expirar um ID
_DEDUP_MAX   = 1000  # máximo de IDs em memória

def _is_duplicate(message_id: str | None) -> bool:
    if not message_id:
        return False
    now = time.monotonic()
    # Remove expirados
    cutoff = now - _DEDUP_TTL
    while _processed_ids and next(iter(_processed_ids.values())) < cutoff:
        _processed_ids.popitem(last=False)
    # Limpa se cheio
    while len(_processed_ids) >= _DEDUP_MAX:
        _processed_ids.popitem(last=False)
    if message_id in _processed_ids:
        return True
    _processed_ids[message_id] = now
    return False

# ── Lock global (apenas 1 mensagem processada por vez, qualquer número) ───
_global_lock = asyncio.Lock()


# ── Mensagem normalizada ───────────────────────────────────────────────────
class WhatsAppMessage:
    """Representação única de uma mensagem, independente do formato do Z-API."""

    def __init__(self, phone, text=None, media_url=None, media_type=None,
                 is_audio=False, sender_name=None, message_id=None):
        self.phone = phone
        self.text = text
        self.media_url = media_url
        self.media_type = media_type            # text | audio | image | video | document
        self.is_audio = is_audio
        self.sender_name = sender_name or "Cliente"
        self.message_id = message_id
        self.timestamp = datetime.now()


# ── Parser do payload Z-API ────────────────────────────────────────────────
def parse_zapi_payload(data: dict):
    """
    Normaliza o payload recebido. Suporta:
      • formato real do Z-API (campos flat: text.message, image.imageUrl, ...)
      • formato de teste aninhado: {"message": {...}}

    Retorna um WhatsAppMessage ou None (quando a mensagem deve ser ignorada:
    enviada pelo próprio bot, grupo, status de entrega, sem conteúdo).
    """
    if not isinstance(data, dict):
        return None

    # Desempacota o formato de teste {"message": {...}}
    inner = data.get("message")
    if isinstance(inner, dict) and ("phone" in inner or "sender" in inner):
        data = inner

    # Ignora eco das próprias mensagens (evita loop infinito)
    if data.get("fromMe") is True:
        return None

    # Ignora grupos, newsletters e respostas de status
    if data.get("isGroup") or data.get("isNewsletter") or data.get("isStatusReply"):
        return None

    phone = data.get("phone") or str(data.get("sender", "")).replace("+", "").strip()
    if not phone:
        return None
    # Normaliza: remove tudo que não é dígito (ex: +55 → 55, espaços, hífens)
    import re as _re
    phone = _re.sub(r"\D", "", phone)

    sender_name = data.get("senderName") or data.get("chatName") or "Cliente"
    message_id = data.get("messageId") or data.get("id")

    # ── Áudio ──
    audio = data.get("audio")
    if isinstance(audio, dict) and audio.get("audioUrl"):
        return WhatsAppMessage(phone=phone, media_url=audio["audioUrl"],
                               media_type="audio", is_audio=True,
                               sender_name=sender_name, message_id=message_id)

    # ── Imagem ──
    image = data.get("image")
    if isinstance(image, dict) and image.get("imageUrl"):
        return WhatsAppMessage(phone=phone, text=image.get("caption", ""),
                               media_url=image["imageUrl"], media_type="image",
                               sender_name=sender_name, message_id=message_id)

    # ── Vídeo ──
    video = data.get("video")
    if isinstance(video, dict) and video.get("videoUrl"):
        return WhatsAppMessage(phone=phone, text=video.get("caption", ""),
                               media_url=video["videoUrl"], media_type="video",
                               sender_name=sender_name, message_id=message_id)

    # ── Documento ──
    document = data.get("document")
    if isinstance(document, dict) and document.get("documentUrl"):
        return WhatsAppMessage(phone=phone, text=document.get("caption", ""),
                               media_url=document["documentUrl"], media_type="document",
                               sender_name=sender_name, message_id=message_id)

    # ── Texto (text pode ser {"message": "..."} ou string direta) ──
    text_node = data.get("text")
    if isinstance(text_node, dict):
        text = text_node.get("message", "")
    elif isinstance(text_node, str):
        text = text_node
    else:
        text = data.get("body", "")  # fallback para outros formatos

    if text and text.strip():
        return WhatsAppMessage(phone=phone, text=text.strip(), media_type="text",
                               sender_name=sender_name, message_id=message_id)

    # Sem conteúdo aproveitável (ex.: callback de status de entrega)
    return None


# ── Processamento em background ────────────────────────────────────────────
async def handle_message(wa_message: WhatsAppMessage):
    """
    Processa a mensagem pelo pipeline e devolve a resposta pelo WhatsApp.
    Lock global garante que apenas 1 mensagem é processada por vez.
    """
    async with _global_lock:
        try:
            response = await process_whatsapp_message(wa_message)

            if not response or not response.strip():
                logger.info(f"[WEBHOOK] Sem resposta a enviar para {wa_message.phone}")
                return

            if ZAPI_CONFIGURED:
                sent = await zapi.send_with_typing(wa_message.phone, response)
                if sent:
                    logger.info(f"[WEBHOOK] Resposta enviada para {wa_message.phone}")
                else:
                    logger.error(f"[WEBHOOK] Falha ao enviar resposta para {wa_message.phone}")
            else:
                logger.info(f"[WEBHOOK] (Z-API off) Resposta gerada p/ {wa_message.phone}: "
                            f"{response[:80]}")
        except Exception as e:
            logger.error(f"[WEBHOOK] Erro ao processar {wa_message.phone}: {e}", exc_info=True)


# ── Catch-up de mensagens perdidas ────────────────────────────────────────
# Ao iniciar, busca mensagens recebidas enquanto o servidor estava off e
# reprocessa qualquer uma que não tenha registro no banco.
CATCHUP_HOURS = int(os.getenv("CATCHUP_HOURS", "24"))

import re as _re_global


def _extract_ts(msg: dict) -> float:
    """
    Extrai timestamp (epoch segundos) de um objeto de mensagem Z-API.
    Z-API pode usar vários campos dependendo da versão:
      momentsAt, timestamp, messageTimestamp, t, time
    Valores > 1e10 são em milissegundos e são convertidos.
    """
    for field in ("momentsAt", "timestamp", "messageTimestamp", "t", "time", "date"):
        v = msg.get(field)
        if v and isinstance(v, (int, float)) and v > 0:
            if v > 1e10:
                return v / 1000.0
            return float(v)
    return 0.0


def _normalize_phone(raw: str) -> str:
    return _re_global.sub(r"\D", "", str(raw).split("@")[0])


async def _do_catchup(extra_phones: list[str] | None = None) -> int:
    """
    Busca mensagens perdidas e agenda as que não foram processadas.
    Retorna o número de conversas agendadas.

    extra_phones: lista adicional de telefones para verificar mesmo que não
                  estejam na lista de chats da Z-API (ex.: número específico).
    """
    cutoff = time.time() - CATCHUP_HOURS * 3600

    try:
        chats = await zapi.get_chats(page_size=200)
    except Exception as e:
        logger.error(f"[CATCHUP] Falha ao buscar chats: {e}")
        return 0

    # Monta lista de phones a verificar: chats + extras fornecidos
    phones_to_check: list[str] = []
    seen: set[str] = set()

    for chat in (chats or []):
        p = _normalize_phone(chat.get("phone", ""))
        if p and p not in seen:
            seen.add(p)
            phones_to_check.append(p)

    for ep in (extra_phones or []):
        p = _normalize_phone(ep)
        if p and p not in seen:
            seen.add(p)
            phones_to_check.append(p)

    if not phones_to_check:
        logger.info("[CATCHUP] Nenhum chat / telefone para verificar")
        return 0

    logger.info(f"[CATCHUP] Verificando {len(phones_to_check)} número(s) (janela {CATCHUP_HOURS}h)...")

    agendadas = 0
    for phone in phones_to_check:
        last_ts = Conversation.get_last_timestamp(phone)
        since   = max(cutoff, last_ts)

        try:
            messages = await zapi.get_chat_messages(phone, page_size=30)
        except Exception as exc:
            logger.debug(f"[CATCHUP] Erro ao buscar msgs de {phone}: {exc}")
            continue

        if not messages:
            continue

        # Log de diagnóstico: mostra campos do primeiro msg (apenas na primeira vez)
        if phone == phones_to_check[0]:
            sample = messages[0] if messages else {}
            ts_sample = _extract_ts(sample)
            logger.debug(
                f"[CATCHUP] Estrutura da msg (phone={phone}): "
                f"keys={list(sample.keys())[:12]}  ts_extraído={ts_sample}"
            )

        pending = []
        for msg in messages:
            if msg.get("fromMe"):
                continue
            ts = _extract_ts(msg)
            if ts == 0:
                # Sem timestamp — inclui se não temos registro nenhum deste número
                if last_ts == 0:
                    pending.append((time.time(), msg))
                continue
            if ts > since:
                pending.append((ts, msg))

        if not pending:
            continue

        pending.sort(key=lambda x: x[0])
        _, latest_msg = pending[-1]

        wa_message = parse_zapi_payload(latest_msg)
        if wa_message and not _is_duplicate(wa_message.message_id):
            logger.info(
                f"[CATCHUP] Mensagem perdida de {phone} "
                f"({len(pending)} no total, ts_since={since:.0f}) — agendando"
            )
            _schedule_flush(phone, wa_message)
            agendadas += 1

    return agendadas


@app.on_event("startup")
async def start_followup_loop():
    """Inicia o loop de follow-up em background."""
    if FOLLOWUP_ENABLED:
        asyncio.create_task(_followup_loop())
        logger.info(
            f"[FOLLOWUP] Loop iniciado — idle={FOLLOWUP_IDLE_HOURS}h, "
            f"max={FOLLOWUP_MAX_ATTEMPTS} tentativas, "
            f"intervalo={FOLLOWUP_CHECK_INTERVAL}s"
        )
    else:
        logger.info("[FOLLOWUP] Desativado (FOLLOWUP_ENABLED=false)")


@app.on_event("startup")
async def catchup_missed_messages():
    """Dispara catch-up em background para não bloquear o startup do servidor."""
    if not ZAPI_CONFIGURED:
        logger.info("[CATCHUP] Z-API não configurado — pulando catch-up")
        return

    async def _run():
        await asyncio.sleep(5)  # aguarda o servidor estabilizar e passar no health check
        agendadas = await _do_catchup()
        logger.info(f"[CATCHUP] Concluído — {agendadas} conversa(s) retomada(s)")

    asyncio.create_task(_run())


# ── Endpoints ──────────────────────────────────────────────────────────────
@app.post("/webhook/messages")
async def receive_message(request: Request):
    """
    Recebe mensagens do Z-API. Responde 200 imediatamente e coloca a mensagem
    no buffer de debounce — o bot só processa após DEBOUNCE_SECONDS segundos
    sem novas mensagens do mesmo número, combinando tudo numa chamada única.
    """
    try:
        data = await request.json()
    except Exception:
        return JSONResponse(status_code=400,
                            content={"status": "error", "message": "JSON inválido"})

    wa_message = parse_zapi_payload(data)
    if wa_message is None:
        return JSONResponse({"status": "ignored"})

    # Deduplicação: ignora se já processou este messageId
    if _is_duplicate(wa_message.message_id):
        logger.info(f"[WEBHOOK] Duplicata ignorada: {wa_message.message_id}")
        return JSONResponse({"status": "ignored", "reason": "duplicate"})

    logger.info(f"[WEBHOOK] {wa_message.media_type} de {wa_message.phone} "
                f"({wa_message.sender_name}) → buffer")

    # Cliente respondeu → cancela controle de follow-up para este número
    FollowUp.reset(wa_message.phone)

    _schedule_flush(wa_message.phone, wa_message)
    return JSONResponse({"status": "buffered", "phone": wa_message.phone,
                         "debounce_s": DEBOUNCE_SECONDS})


@app.post("/webhook/test")
async def test_message(request: Request):
    """
    Endpoint de teste local: processa SÍNCRONO e devolve a resposta no corpo.
    Útil para testar o pipeline sem o Z-API. Aceita {"phone": "...", "text": "..."}.
    """
    try:
        data = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": "JSON inválido"})

    wa_message = parse_zapi_payload(data)
    if wa_message is None:
        # Aceita também o formato simples {"phone","text"}
        phone = data.get("phone")
        text = data.get("text")
        if not (phone and text):
            return JSONResponse(status_code=400,
                                content={"error": "Informe phone e text"})
        wa_message = WhatsAppMessage(phone=phone, text=text, media_type="text")

    response = await process_whatsapp_message(wa_message)
    return JSONResponse({
        "status": "ok",
        "phone": wa_message.phone,
        "pipeline": PIPELINE_MODE,
        "response": response,
    })


@app.post("/webhook/catchup")
async def manual_catchup(request: Request):
    """
    Dispara o catch-up manualmente para recuperar mensagens perdidas.

    Body JSON opcional:
      {"phones": ["5511912345678"]}   → verifica esses números além dos chats normais

    Útil quando um número mandou mensagem enquanto o servidor estava off mas
    não apareceu na lista de chats da Z-API.
    """
    extra_phones: list[str] = []
    try:
        body = await request.json()
        extra_phones = body.get("phones", [])
    except Exception:
        pass

    agendadas = await _do_catchup(extra_phones=extra_phones or None)
    return JSONResponse({
        "status": "ok",
        "agendadas": agendadas,
        "extra_phones": extra_phones,
    })


@app.get("/webhook/catchup")
async def manual_catchup_get(phone: str = ""):
    """
    Versão GET do catchup — aceita ?phone=5511912345678 para verificar
    um número específico. Pode ser chamado direto do navegador.
    """
    extra = [phone] if phone else None
    agendadas = await _do_catchup(extra_phones=extra)
    return JSONResponse({
        "status": "ok",
        "agendadas": agendadas,
        "phone_extra": phone or None,
    })


@app.post("/webhook/status")
async def message_status(request: Request):
    """Recebe atualizações de status (entregue, lido). Apenas registra."""
    try:
        data = await request.json()
        logger.info(f"[STATUS] {data.get('status', '?')} — {data.get('phone', '?')}")
    except Exception:
        pass
    return JSONResponse({"status": "ok"})


@app.get("/health")
async def health_check():
    """Health check completo: webhook + Ollama + Z-API."""
    import httpx
    ollama_ok = False
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get("http://localhost:11434/api/tags")
            ollama_ok = r.status_code == 200
    except Exception:
        pass
    return {
        "status": "ok",
        "service": "ImagenAI Webhook",
        "pipeline": PIPELINE_MODE,
        "zapi_configured": ZAPI_CONFIGURED,
        "ollama_ok": ollama_ok,
        "global_lock_locked": _global_lock.locked(),
        "dedup_cache": len(_processed_ids),
    }


@app.get("/")
def root():
    return {
        "service": "ImagenAI Webhook Server",
        "version": "2.1",
        "pipeline": PIPELINE_MODE,
        "endpoints": {
            "messages": "POST /webhook/messages",
            "test": "POST /webhook/test",
            "status": "POST /webhook/status",
            "health": "GET /health",
            "catchup": "GET /webhook/catchup?phone=5511912345678  |  POST /webhook/catchup {phones:[...]}",
        },
    }


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("WEBHOOK_API_PORT", "8002"))
    logger.info(f"[WEBHOOK] Iniciando em http://localhost:{port} (pipeline: {PIPELINE_MODE})")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
