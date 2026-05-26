import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

load_dotenv()

from storage.models import init_db
from storage.conversations import ConversationStore
from integrations.zapi import ZAPIClient
from integrations.notifier import TelegramNotifier
from crew.orchestrator import run_crew, run_prompt_generation, run_negotiation_crew
from crew.email_outbound import run_email_crew
from crew.meta_ads import run_ads_crew
from integrations.magnific_generator import MagnificGenerator, MagnificGeneratorError
from board.models import Card as BoardCard
from crew.lesson_extractor import extract_and_save
from storage.agent_memory import memory_manager
import events

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_DIR = Path("logs")
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)
logger = logging.getLogger("main")

_triage_log = open(LOG_DIR / "triage.jsonl", "a", buffering=1)


def log_triage(phone: str, message: str, result: Any):
    entry = {
        "ts": datetime.utcnow().isoformat(),
        "phone": phone,
        "message": message[:200],
        "state": getattr(result, "new_state", None),
        "next_agent": getattr(result, "next_agent", None),
        "reasoning": getattr(result, "reasoning", None),
    }
    _triage_log.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ── Singletons ────────────────────────────────────────────────────────────────
store = ConversationStore()
zapi = ZAPIClient()
notifier = TelegramNotifier()
magnific = MagnificGenerator()

# ── Rate limiting ─────────────────────────────────────────────────────────────
_last_sent: dict[str, float] = {}
RATE_LIMIT_SECONDS = 3

# ── Message buffer ────────────────────────────────────────────────────────────
_pending: dict[str, list[str]] = {}
_pending_tasks: dict[str, asyncio.Task] = {}
BUFFER_WAIT = 10


# ── Business hours ────────────────────────────────────────────────────────────
def in_business_hours() -> bool:
    start = int(os.getenv("BUSINESS_HOURS_START", "8"))
    end = int(os.getenv("BUSINESS_HOURS_END", "20"))
    return start <= datetime.now().hour < end


# ── Core WhatsApp processor ───────────────────────────────────────────────────
async def process_production_pipeline(phone: str, image_url: str, lead_data: dict):
    """
    Pipeline de produção: gera prompt → deixa PRONTO NO BOARD para você gerar no Magnific.
    Você usa seu Premium+ UNLIMITED para gerar a imagem.
    """
    try:
        conv = store.get_or_create(phone)
        briefing = lead_data or {}

        # 1. Gera prompt otimizado para geração de imagem
        events.emit("agent_start", "PROMPT_ENGINEER", "whatsapp", phone=phone, message="Gerando prompt criativo...")
        image_prompt = await asyncio.to_thread(run_prompt_generation, briefing)
        logger.info("Prompt para %s: %s", phone, image_prompt[:100])

        # 2. Cria card no board PRONTO PARA VOCÊ GERAR
        cliente_nome = briefing.get("descricao", "Cliente")[:50]
        card_id = BoardCard.create(
            phone=phone,
            cliente_nome=cliente_nome,
            imagem_referencia_url=image_url,
            prompt=image_prompt,
        )
        logger.info("Card #%s criado no board para %s", card_id["id"], phone)

        # 3. Avisa o cliente que a prévia está pronta (você vai gerar)
        caption = (
            f"✨ Sua solicitação está pronta para geração!\n\n"
            f"📋 Card #{card_id['id']} está no board local.\n"
            f"🎨 Gere a imagem no Magnific usando o prompt otimizado.\n"
            f"📸 Depois suba o resultado no board.\n\n"
            f"Se precisar ajustes, o cliente me avisa e regeneramos!"
        )
        await zapi.send_with_typing(phone, caption)
        store.add_message(phone, "assistant", caption)

        # 4. Nota para você acessar o board
        await notifier.send(
            f"📋 Card #{card_id['id']} pronto no board!\n"
            f"Cliente: {cliente_nome}\n"
            f"Acesse: http://localhost:8001"
        )

        events.emit("card_pronto", "BOARD", "whatsapp", phone=phone, card_id=card_id["id"])

    except Exception as exc:
        logger.exception("Production pipeline error para %s", phone)
        await zapi.send_with_typing(phone, "Tive um problema técnico, desculpe! Já resolvo.")
        await notifier.notify_error(phone, f"Production pipeline: {str(exc)[:200]}")


async def process_message(phone: str, combined_message: str):
    now = time.monotonic()
    if now - _last_sent.get(phone, 0) < RATE_LIMIT_SECONDS:
        logger.info("Rate limited %s", phone)
        return
    _last_sent[phone] = now

    if not in_business_hours():
        reply = "Recebi sua mensagem! Te respondo amanhã pela manhã. 🙂"
        await zapi.send_with_typing(phone, reply)
        store.add_message(phone, "user", combined_message)
        store.add_message(phone, "assistant", reply)
        await notifier.send(f"📵 Fora do horário — lead `{phone}` enviou mensagem.")
        return

    conv = store.get_or_create(phone)
    history = store.get_history(phone)
    store.add_message(phone, "user", combined_message)

    # Primeiro serviço grátis: True enquanto "primeiro_servico_feito" não estiver no lead_data
    is_first_client = not bool((conv.lead_data or {}).get("primeiro_servico_feito"))

    try:
        result = await asyncio.to_thread(
            run_crew, phone, combined_message, history, conv.state, is_first_client
        )
    except Exception as exc:
        logger.exception("Crew error for %s", phone)
        await notifier.notify_error(phone, str(exc))
        await zapi.send_with_typing(phone, "Tive um problema técnico, já te respondo em instantes.")
        return

    log_triage(phone, combined_message, result)
    store.update_state(phone, result.new_state, result.lead_data)

    if result.new_state == "HUMANO":
        await notifier.notify_human_needed(phone, combined_message)
        asyncio.create_task(asyncio.to_thread(
            extract_and_save, phone, "HUMANO",
            store.get_history(phone), result.lead_data
        ))
        return

    if result.new_state == "FRIO":
        logger.info("Lead %s classified FRIO — no reply", phone)
        asyncio.create_task(asyncio.to_thread(
            extract_and_save, phone, "FRIO",
            store.get_history(phone), result.lead_data
        ))
        return

    # PRODUCAO: dispara o pipeline Magnific em background
    if result.new_state == "PRODUCAO":
        image_url = result.lead_data.get("imagem_referencia_url")
        if not image_url:
            logger.error("PRODUCAO state sem imagem_referencia_url para %s", phone)
            await zapi.send_with_typing(phone, "Préciso da sua imagem de referência! Pode enviar?")
            return
        asyncio.create_task(process_production_pipeline(phone, image_url, result.lead_data))
        return

    if result.new_state == "FECHADO" and not store.was_notified(phone):
        gratis_tag = " 🎁 (1º serviço grátis)" if result.lead_data.get("primeiro_servico_gratis") else ""
        await notifier.send(
            f"🎉 *Pedido fechado!{gratis_tag}* — `{phone}`\n"
            f"Tipo: {result.lead_data.get('tipo', '-')} | "
            f"Descrição: {result.lead_data.get('descricao', '-')[:80]}"
        )
        store.mark_notified(phone)
        await events.emit_async("pedido_fechado", "FECHADOR", "whatsapp",
                                phone=phone, lead_data=result.lead_data)
        asyncio.create_task(asyncio.to_thread(
            extract_and_save, phone, "FECHADO",
            store.get_history(phone), result.lead_data
        ))

    if result.response:
        sent = await zapi.send_with_typing(phone, result.response, delay_ms=1200)
        if sent:
            store.add_message(phone, "assistant", result.response)
        _last_sent[phone] = time.monotonic()


# ── Message buffer handler ────────────────────────────────────────────────────
async def _flush_buffer(phone: str):
    await asyncio.sleep(BUFFER_WAIT)
    messages = _pending.pop(phone, [])
    _pending_tasks.pop(phone, None)
    if messages:
        await process_message(phone, " | ".join(messages))


# ── FastAPI ───────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info("Bot HQ started")
    yield
    _triage_log.close()


app = FastAPI(title="Bot HQ", lifespan=lifespan)

# Serve frontend
app.mount("/static", StaticFiles(directory="frontend"), name="static")


@app.get("/")
async def frontend():
    return FileResponse("frontend/index.html")


@app.get("/landing")
async def landing():
    return FileResponse("frontend/landing.html")


# ── WebSocket ─────────────────────────────────────────────────────────────────
@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    events.register(ws)
    logger.info("Frontend connected via WebSocket")
    try:
        while True:
            await ws.receive_text()   # keep alive / ping
    except WebSocketDisconnect:
        events.unregister(ws)
        logger.info("Frontend disconnected")


# ── Health ────────────────────────────────────────────────────────────────────
@app.get("/health")
async def health():
    return {"status": "ok", "time": datetime.utcnow().isoformat()}


# ── WhatsApp webhook ──────────────────────────────────────────────────────────
@app.post("/webhook/whatsapp")
async def whatsapp_webhook(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return Response(status_code=400)

    if payload.get("fromMe") or payload.get("isFromMe"):
        return Response(status_code=200)

    msg_type = (payload.get("type") or "").lower()
    if msg_type not in ("text", "image", ""):
        return Response(status_code=200)

    phone = (
        payload.get("phone") or
        payload.get("from", "") or
        payload.get("sender", {}).get("phone", "")
    )
    phone = phone.replace("+", "").replace("-", "").replace(" ", "").split("@")[0]

    # Processa texto
    if msg_type in ("text", ""):
        text = (
            payload.get("text", {}).get("message") or
            payload.get("body") or
            payload.get("message", "") or ""
        )
        if not phone or not text:
            return Response(status_code=200)
        _pending.setdefault(phone, []).append(text)
        existing = _pending_tasks.get(phone)
        if existing and not existing.done():
            existing.cancel()
        _pending_tasks[phone] = asyncio.create_task(_flush_buffer(phone))
        return Response(status_code=200)

    # Processa imagem
    if msg_type == "image":
        if not phone:
            return Response(status_code=200)
        image_url = (
            payload.get("image", {}).get("url") or
            payload.get("image", {}).get("urlDownload") or
            payload.get("url") or ""
        )
        if not image_url:
            logger.warning("Imagem recebida mas sem URL para %s", phone)
            return Response(status_code=200)

        conv = store.get_or_create(phone)
        history = store.get_history(phone)
        store.add_message(phone, "user", f"[IMAGEM: {image_url}]")

        # Triador analisa a mensagem de imagem
        message_for_triage = "[Cliente enviou imagem de referência]"
        is_first = not bool((conv.lead_data or {}).get("primeiro_servico_feito"))

        try:
            result = await asyncio.to_thread(
                run_crew, phone, message_for_triage, history, conv.state, is_first
            )
        except Exception as exc:
            logger.exception("Crew error para imagem %s", phone)
            await notifier.notify_error(phone, f"Imagem processing: {str(exc)[:100]}")
            await zapi.send_with_typing(phone, "Tive um problema técnico, já te respondo.")
            return Response(status_code=200)

        log_triage(phone, message_for_triage, result)
        store.update_state(phone, result.new_state, result.lead_data)

        # Salva URL da imagem no lead_data se PRODUCAO
        if result.new_state == "PRODUCAO":
            result.lead_data["imagem_referencia_url"] = image_url
            store.update_state(phone, "PRODUCAO", result.lead_data)
            asyncio.create_task(process_production_pipeline(phone, image_url, result.lead_data))
            return Response(status_code=200)

        # Se não for PRODUCAO, triador diz qual agente trata
        if result.response:
            sent = await zapi.send_with_typing(phone, result.response)
            if sent:
                store.add_message(phone, "assistant", result.response)

        return Response(status_code=200)

    return Response(status_code=200)


# ── Test endpoint (sem WhatsApp real) ─────────────────────────────────────────
@app.post("/webhook/test")
async def test_webhook(request: Request):
    payload = await request.json()
    phone = payload.get("phone", "5511999999999")
    text = payload.get("text", "")
    if not text:
        return {"error": "text required"}

    _pending.setdefault(phone, []).append(text)
    existing = _pending_tasks.get(phone)
    if existing and not existing.done():
        existing.cancel()
    _pending_tasks[phone] = asyncio.create_task(_flush_buffer(phone))

    return {"status": "queued", "phone": phone, "text": text}


# ── Email outbound endpoint ───────────────────────────────────────────────────
@app.post("/email/generate")
async def generate_email(request: Request):
    """
    Generate a cold email sequence for a company.
    Body: {"cnpj": "12345678000199", "email": "dono@empresa.com.br"}
    """
    payload = await request.json()
    cnpj_digits = payload.get("cnpj", "").replace(".", "").replace("/", "").replace("-", "")
    target_email = payload.get("email", "")

    if not cnpj_digits or not target_email:
        return {"error": "cnpj and email required"}

    cnpj_obj = await lookup_cnpj(cnpj_digits)
    if not cnpj_obj:
        return {"error": "CNPJ not found or invalid"}

    company_data = cnpj_obj.to_dict()

    try:
        result = await asyncio.to_thread(run_email_crew, company_data, target_email)
        await events.emit_async("email_sent", "ESTRATEGISTA_SEQUENCIA", "email",
                                company=result.company_name, emails_count=len(result.emails))
        return {
            "company": result.company_name,
            "target_email": result.target_email,
            "emails": result.emails,
            "profile": result.profile_analysis,
        }
    except Exception as exc:
        logger.exception("Email crew error")
        return {"error": str(exc)}


# ── Meta Ads endpoint ─────────────────────────────────────────────────────────
@app.get("/memories")
async def get_memories(limit: int = 20):
    return memory_manager.get_recent(limit=limit)


@app.post("/ads/optimize")
async def optimize_ads(request: Request):
    """
    Run the Meta Ads optimization crew.
    Body: {"campaigns": [...], "leads_quality": [...]}
    """
    payload = await request.json()
    campaigns = payload.get("campaigns", [])
    leads_quality = payload.get("leads_quality", [])

    if not campaigns:
        return {"error": "campaigns data required"}

    try:
        result = await asyncio.to_thread(run_ads_crew, campaigns, leads_quality)
        return {
            "actions_executed": result.actions_executed,
            "actions_pending": result.actions_pending,
            "new_creatives": result.new_creatives,
            "summary": result.summary,
        }
    except Exception as exc:
        logger.exception("Ads crew error")
        return {"error": str(exc)}
