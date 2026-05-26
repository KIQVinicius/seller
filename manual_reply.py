#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
manual_reply.py — Resposta manual com contexto completo

Uso:
    python manual_reply.py <telefone> "<mensagem do cliente>"

Exemplos:
    python manual_reply.py 5511916593492 "meu nome e Allan"
    python manual_reply.py 5511916593492 "quanto custa?"
    python manual_reply.py 5511912345678 "oi, vi sua propaganda"

O script:
  1. Le o historico existente no banco local
  2. Tenta buscar historico adicional no Z-API (se disponivel)
  3. Mostra o contexto completo antes de agir
  4. Injeta a mensagem do cliente no historico
  5. Chama o pipeline com contexto completo
  6. Envia a resposta via WhatsApp
  7. Salva tudo no banco

Dessa forma o bot nunca perde o fio da conversa, mesmo que tenha ficado offline.
"""

import asyncio
import sys
import os
import json

# UTF-8 no Windows
if sys.platform == "win32":
    os.system("chcp 65001 > nul 2>&1")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")

from integrations.zapi import ZAPIClient
from board.models import Conversation
from crew.pipeline_simple import process_whatsapp_message
from board.models import ClientProfile

import re as _re


def _normalize_phone(raw: str) -> str:
    return _re.sub(r"\D", "", raw)


def _extract_ts(msg: dict) -> float:
    for field in ("momentsAt", "timestamp", "messageTimestamp", "t", "time", "date"):
        v = msg.get(field)
        if v and isinstance(v, (int, float)) and v > 0:
            return v / 1000.0 if v > 1e10 else float(v)
    return 0.0


def _extract_text(msg: dict) -> str:
    text_node = msg.get("text")
    if isinstance(text_node, dict):
        return text_node.get("message", "")
    if isinstance(text_node, str):
        return text_node
    return msg.get("body", "") or msg.get("caption", "") or ""


class FakeWAMessage:
    def __init__(self, phone, text, sender_name="Cliente", media_type="text",
                 media_url=None, is_audio=False, message_id=None):
        self.phone = phone
        self.text = text
        self.sender_name = sender_name
        self.media_type = media_type
        self.media_url = media_url
        self.is_audio = is_audio
        self.message_id = message_id


async def get_zapi_history(zapi: ZAPIClient, phone: str, page_size: int = 30) -> list:
    """Tenta buscar historico do Z-API. Retorna lista vazia se nao disponivel."""
    try:
        msgs = await zapi.get_chat_messages(phone, page_size=page_size)
        return msgs or []
    except Exception:
        return []


def show_history(phone: str, db_history: list, zapi_msgs: list):
    """Exibe o historico encontrado de forma legivel."""
    print("\n" + "=" * 60)
    print(f"  HISTORICO DE {phone}")
    print("=" * 60)

    if not db_history and not zapi_msgs:
        print("  (nenhum historico encontrado — conversa nova)")
        print("=" * 60)
        return

    if db_history:
        print(f"\n  [BANCO LOCAL — {len(db_history)} mensagem(ns)]\n")
        for h in db_history[-10:]:  # ultimas 10
            role = "BOT  " if h.get("role") == "agente" else "CLIENTE"
            msg = (h.get("message") or "")[:120]
            print(f"  {role}: {msg}")
    else:
        print("\n  [BANCO LOCAL] Vazio — sistema estava offline")

    if zapi_msgs:
        client_msgs = [m for m in zapi_msgs if not m.get("fromMe")]
        bot_msgs    = [m for m in zapi_msgs if m.get("fromMe")]
        print(f"\n  [Z-API] {len(client_msgs)} msg(s) do cliente | {len(bot_msgs)} msg(s) do bot")
        # Mostra ultimas msgs do cliente no Z-API
        for m in client_msgs[-5:]:
            txt = _extract_text(m)[:100]
            if txt:
                print(f"  ZAPI-CLIENTE: {txt}")
    else:
        print("\n  [Z-API] Historico nao disponivel para este numero")

    print("=" * 60)


async def rebuild_history_from_zapi(phone: str, zapi_msgs: list, db_history: list):
    """
    Se o banco estiver vazio mas o Z-API tiver msgs, recria o historico no banco.
    Apenas injeta mensagens que ainda nao estao no banco (por timestamp).
    """
    if not zapi_msgs or db_history:
        return 0  # banco ja tem dados, nao sobrescreve

    saved = 0
    sorted_msgs = sorted(zapi_msgs, key=_extract_ts)

    for msg in sorted_msgs:
        text = _extract_text(msg)
        if not text.strip():
            continue
        role = "agente" if msg.get("fromMe") else "cliente"
        Conversation.save_message(phone, text, role=role, state="INICIANDO")
        saved += 1

    if saved:
        print(f"\n  Reconstruido {saved} mensagem(ns) do Z-API no banco local.")

    return saved


async def main():
    # --dry-run: mostra historico e resposta gerada, mas NAO envia
    dry_run = "--dry-run" in sys.argv
    args    = [a for a in sys.argv[1:] if a != "--dry-run"]

    if len(args) < 2:
        print(__doc__)
        print("\nUso: python manual_reply.py <telefone> \"<mensagem do cliente>\" [--dry-run]")
        print("Ex:  python manual_reply.py 5511916593492 \"meu nome e Allan\"")
        print("Ex:  python manual_reply.py 5511916593492 \"quanto custa?\" --dry-run")
        sys.exit(1)

    phone       = _normalize_phone(args[0])
    client_text = " ".join(args[1:])
    sender_name = "Cliente"

    print(f"\n{'='*60}")
    print(f"  RESPOSTA MANUAL")
    print(f"  Telefone : {phone}")
    print(f"  Mensagem : {client_text}")
    print(f"{'='*60}")

    zapi = ZAPIClient()

    # 1. Historico local
    db_history = Conversation.get_history(phone)

    # 2. Historico Z-API (pode estar vazio)
    if dry_run:
        print("\n  [DRY-RUN] Modo visualizacao — nenhuma mensagem sera enviada.\n")

    print("  Buscando historico no Z-API...")
    zapi_msgs = await get_zapi_history(zapi, phone)

    # 3. Exibe o que foi encontrado
    show_history(phone, db_history, zapi_msgs)

    # 4. Se banco vazio mas Z-API tem dados, reconstroi
    rebuilt = await rebuild_history_from_zapi(phone, zapi_msgs, db_history)
    if rebuilt:
        db_history = Conversation.get_history(phone)

    # 5. Tenta extrair/confirmar nome do cliente no historico local
    nome_atual = ClientProfile.get_nome(phone)
    if not nome_atual:
        # Procura no historico do banco mensagens de cliente que revelam o nome
        for h in db_history:
            if h.get("role") != "cliente":
                continue
            msg_lower = (h.get("message") or "").lower()
            for palavra in ["meu nome e", "meu nome eh", "meu nome é", "me chamo", "sou o", "sou a", "pode me chamar de"]:
                if palavra in msg_lower:
                    partes = msg_lower.split(palavra)
                    if len(partes) > 1:
                        possivel_nome = partes[1].strip().split()[0].strip(".,!?").capitalize()
                        if len(possivel_nome) > 2:
                            print(f"\n  Nome detectado no historico: {possivel_nome}")
                            ClientProfile.save_nome(phone, possivel_nome)
                            nome_atual = possivel_nome
                            break
            # Tambem verifica se a mensagem e apenas um nome (resposta curta ao "como posso te chamar")
            if not nome_atual:
                palavras = msg_lower.strip().split()
                if len(palavras) == 1 and len(palavras[0]) > 2 and palavras[0].isalpha():
                    possivel_nome = palavras[0].capitalize()
                    # Confirma que a mensagem anterior do bot perguntou o nome
                    idx = db_history.index(h)
                    if idx > 0:
                        prev = db_history[idx - 1]
                        if prev.get("role") == "agente" and "chamar" in (prev.get("message") or "").lower():
                            print(f"\n  Nome detectado (resposta ao bot): {possivel_nome}")
                            ClientProfile.save_nome(phone, possivel_nome)
                            nome_atual = possivel_nome

    print(f"\n  Nome atual no perfil: {nome_atual or '(nenhum)'}")
    print(f"\n  Processando pelo pipeline...")

    # 6. Salva a mensagem do cliente no banco ANTES de processar
    Conversation.save_message(phone, client_text, role="cliente", state="INICIANDO")

    # 7. Pipeline com historico completo
    wa = FakeWAMessage(phone=phone, text=client_text, sender_name=sender_name)
    response = await process_whatsapp_message(wa)

    if not response or not response.strip():
        print("\n  Pipeline nao gerou resposta.")
        return

    print(f"\n  Resposta gerada:\n  {response[:300]}")

    if dry_run:
        print(f"\n  [DRY-RUN] Nao enviado. Use sem --dry-run para enviar de verdade.")
        return

    print(f"\n  Enviando via WhatsApp...")
    sent = await zapi.send_with_typing(phone, response)
    if sent:
        print(f"  Enviado com sucesso!")
    else:
        print(f"  ERRO ao enviar via Z-API.")


if __name__ == "__main__":
    asyncio.run(main())
