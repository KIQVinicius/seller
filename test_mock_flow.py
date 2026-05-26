#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Script de teste com dados mocados.
Simula o fluxo completo: cliente → agent → board → upload → feedback → fechado
Execute com: python test_mock_flow.py
"""

import asyncio
import httpx
import json
import time
import os
import sys
from datetime import datetime

# Fix para Windows UTF-8
if sys.platform == "win32":
    os.system("chcp 65001 > nul 2>&1")
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except:
        pass

BASE_URL = "http://localhost:8001"

# Dados mocados de clientes
MOCK_CLIENTS = [
    {
        "phone": "5511987654321",
        "nome": "João Silva",
        "servico": "Foto de Produto",
        "descricao": "Produto eletrônico com iluminação profissional",
        "referencia": "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?w=600",
    },
    {
        "phone": "5511912345678",
        "nome": "Maria Santos",
        "servico": "Avatar Virtual",
        "descricao": "Avatar 3D para streaming, estilo anime",
        "referencia": "https://images.unsplash.com/photo-1494790108377-be9c29b29330?w=600",
    },
    {
        "phone": "5511998765432",
        "nome": "Carlos Oliveira",
        "servico": "Vídeo Curto",
        "descricao": "Vídeo de 10 segundos para Instagram Reels",
        "referencia": "https://images.unsplash.com/photo-1516321318423-f06f70504c11?w=600",
    },
]

# URLs fake de imagens geradas
FAKE_IMAGES = [
    "https://images.unsplash.com/photo-1579274455448-a2b7e6a0e98d?w=800",
    "https://images.unsplash.com/photo-1513293807515-0026ce82e93d?w=800",
    "https://images.unsplash.com/photo-1506931925387-f9814d47a4fe?w=800",
]

# Prompts mocados (como seriam gerados pelos agentes)
FAKE_PROMPTS = [
    "Professional product photography of sleek electronic device, studio lighting, sharp focus, neutral background, commercial quality, high resolution, product showcase",
    "Anime-style 3D avatar character, vibrant colors, streaming-ready, professional digital art, clean design, modern aesthetic",
    "Dynamic short video clip, 10 seconds, trending Instagram aesthetic, high energy, modern transitions, professional editing",
]


async def create_card(client: httpx.AsyncClient, phone: str, nome: str, servico: str, prompt: str, referencia: str):
    """Cria um card como se fosse um agente deixando pronto."""
    print(f"\n📋 [{nome}] Agent criando card para {servico}...")

    payload = {
        "phone": phone,
        "cliente_nome": nome,
        "imagem_referencia_url": referencia,
        "prompt": prompt,
    }

    response = await client.post(f"{BASE_URL}/api/cards", json=payload)
    if response.status_code == 200:
        card_id = response.json()["id"]
        print(f"   ✅ Card #{card_id} criado! Status: PRONTO")
        return card_id
    else:
        print(f"   ❌ Erro ao criar card: {response.text}")
        return None


async def upload_imagem(client: httpx.AsyncClient, card_id: int, nome: str, imagem_url: str):
    """Simula o usuário uploadando a imagem gerada."""
    print(f"\n📸 [{nome}] Você subindo imagem gerada...")
    await asyncio.sleep(2)  # Simula tempo de geração no Magnific

    payload = {"imagem_final_url": imagem_url}
    response = await client.post(f"{BASE_URL}/api/cards/{card_id}/upload", json=payload)

    if response.status_code == 200:
        print(f"   ✅ Imagem salva! Card movido para ENTREGUE")
        return True
    else:
        print(f"   ❌ Erro ao upload: {response.text}")
        return False


async def request_ajuste(client: httpx.AsyncClient, card_id: int, nome: str, feedback: str, novo_prompt: str):
    """Simula cliente pedindo ajuste."""
    print(f"\n🔄 [{nome}] Cliente pedindo ajuste: '{feedback}'")
    await asyncio.sleep(1)  # Cliente vendo e respondendo

    payload = {
        "feedback": feedback,
        "novo_prompt": novo_prompt,
    }
    response = await client.post(f"{BASE_URL}/api/cards/{card_id}/ajuste", json=payload)

    if response.status_code == 200:
        print(f"   ✅ Ajuste registrado! Card movido para AJUSTE")
        return True
    else:
        print(f"   ❌ Erro ao registrar ajuste: {response.text}")
        return False


async def get_board_status(client: httpx.AsyncClient):
    """Busca e exibe o status do board."""
    response = await client.get(f"{BASE_URL}/api/board")
    if response.status_code == 200:
        board = response.json()
        return board
    return None


async def display_board(client: httpx.AsyncClient):
    """Exibe o estado atual do board de forma legível."""
    board = await get_board_status(client)
    if not board:
        print("❌ Erro ao buscar board")
        return

    print("\n" + "="*70)
    print("📊 ESTADO ATUAL DO BOARD")
    print("="*70)

    print(f"\n📋 PRONTO ({len(board['pronto'])} cards):")
    for card in board['pronto']:
        print(f"  • #{card['id']} | {card['cliente_nome']} ({card['phone'][-4:]})")

    print(f"\n🔄 EM AJUSTE ({len(board['ajuste'])} cards):")
    for card in board['ajuste']:
        print(f"  • #{card['id']} | {card['cliente_nome']} ({card['phone'][-4:]})")
        if card.get('feedback_cliente'):
            print(f"    Feedback: {card['feedback_cliente']}")

    print(f"\n✅ ENTREGUE ({len(board['entregue'])} cards):")
    for card in board['entregue']:
        print(f"  • #{card['id']} | {card['cliente_nome']} ({card['phone'][-4:]})")

    print("\n" + "="*70 + "\n")


async def main():
    """Fluxo principal de teste."""
    print("\n" + "🚀 "*20)
    print("INICIANDO TESTE COM DADOS MOCADOS")
    print("🚀 "*20)

    async with httpx.AsyncClient(timeout=30) as client:
        # Aguarda o server estar pronto
        for i in range(10):
            try:
                await client.get(f"{BASE_URL}/api/board")
                print("✅ Server pronto!\n")
                break
            except:
                if i == 9:
                    print("❌ Server não respondeu. Execute: python run_board.py")
                    return
                print("⏳ Aguardando server...", end="\r")
                await asyncio.sleep(1)

        # ─────────────────────────────────────────────────────────────
        # FASE 1: AGENTES CRIAM CARDS
        # ─────────────────────────────────────────────────────────────
        print("\n" + "="*70)
        print("FASE 1: AGENTES CRIANDO CARDS (PRONTO)")
        print("="*70)

        cards = []
        for i, client_data in enumerate(MOCK_CLIENTS):
            card_id = await create_card(
                client,
                client_data["phone"],
                client_data["nome"],
                client_data["servico"],
                FAKE_PROMPTS[i],
                client_data["referencia"],
            )
            if card_id:
                cards.append({
                    "id": card_id,
                    "phone": client_data["phone"],
                    "nome": client_data["nome"],
                    "imagem_url": FAKE_IMAGES[i % len(FAKE_IMAGES)],
                })
            await asyncio.sleep(1)

        await display_board(client)

        # ─────────────────────────────────────────────────────────────
        # FASE 2: USUÁRIO GERA IMAGENS NO MAGNIFIC
        # ─────────────────────────────────────────────────────────────
        print("\n" + "="*70)
        print("FASE 2: VOCÊ GERANDO IMAGENS NO MAGNIFIC")
        print("="*70)

        uploaded_cards = []
        for card_data in cards[:2]:  # Upload de 2 imagens
            if await upload_imagem(client, card_data["id"], card_data["nome"], card_data["imagem_url"]):
                uploaded_cards.append(card_data)
            await asyncio.sleep(2)

        await display_board(client)

        # ─────────────────────────────────────────────────────────────
        # FASE 3: CLIENTE PEDE AJUSTE
        # ─────────────────────────────────────────────────────────────
        if uploaded_cards:
            print("\n" + "="*70)
            print("FASE 3: CLIENTE PEDINDO AJUSTE")
            print("="*70)

            card_ajuste = uploaded_cards[0]
            feedback = "Aumenta um pouco mais o brilho e deixa as cores mais vibrantes"
            novo_prompt = FAKE_PROMPTS[0].replace("professional", "vibrant, high-contrast professional")

            await request_ajuste(
                client,
                card_ajuste["id"],
                card_ajuste["nome"],
                feedback,
                novo_prompt,
            )

            await display_board(client)

            # Aguarda um pouco e simula upload do ajuste
            print("\n⏳ Aguardando [você regenerar e fazer upload do ajuste]...\n")
            await asyncio.sleep(3)

            if await upload_imagem(client, card_ajuste["id"], card_ajuste["nome"], FAKE_IMAGES[1]):
                print(f"\n✨ Card #{card_ajuste['id']} aprovado e movido para ENTREGUE!")

            await display_board(client)

        # ─────────────────────────────────────────────────────────────
        # RESUMO FINAL
        # ─────────────────────────────────────────────────────────────
        final_board = await get_board_status(client)
        total_pronto = len(final_board['pronto'])
        total_ajuste = len(final_board['ajuste'])
        total_entregue = len(final_board['entregue'])
        total = total_pronto + total_ajuste + total_entregue

        print("\n" + "="*70)
        print("📊 RESUMO FINAL")
        print("="*70)
        print(f"Total de cards processados: {total}")
        print(f"  • Pronto para gerar: {total_pronto}")
        print(f"  • Em ajuste: {total_ajuste}")
        print(f"  • Entregues: {total_entregue}")
        print("\n✅ TESTE CONCLUÍDO!")
        print("\n🌐 Abra o dashboard para ver em tempo real:")
        print("   http://localhost:8001")
        print("="*70 + "\n")


if __name__ == "__main__":
    asyncio.run(main())
