"""
Simulador de conversa end-to-end sem WhatsApp real.
Usa o endpoint /webhook/test e intercepta as chamadas Z-API via mock.

Uso:
    python simulate.py

O script imprime as respostas do bot no terminal conforme a conversa avança.
"""
import asyncio
import httpx
import time

BASE = "http://localhost:8000"
PHONE = "5511988887777"

CONVERSATION = [
    "Oi, vi o anúncio de vocês no Instagram",
    "Tenho uma distribuidora de alimentos",
    "Faturamos uns 18 milhões por ano",
    "Usamos o Sankhya aqui",
    "A maior dor é que os relatórios ficam todos no Excel e cada gerente tem o seu",
    "Eu mesmo decido sobre TI aqui, sou o dono",
    "Quanto custa?",
]


async def send(text: str):
    async with httpx.AsyncClient() as client:
        r = await client.post(
            f"{BASE}/webhook/test",
            json={"phone": PHONE, "text": text},
        )
        return r.json()


async def main():
    print("=== Simulador Bot Prospecção ===\n")
    print(f"Verificando se o servidor está rodando em {BASE}...")

    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{BASE}/health", timeout=5)
            r.raise_for_status()
    except Exception:
        print("ERRO: Servidor não encontrado. Rode primeiro: uvicorn main:app --reload")
        return

    print("Servidor OK!\n")
    print("Instruções:")
    print("- As respostas do bot aparecem nos LOGS do servidor (uvicorn)")
    print("- Este script envia as mensagens com pausa entre elas")
    print("- O buffer de 10s agrupa mensagens rápidas\n")
    print("─" * 50)

    for i, msg in enumerate(CONVERSATION, 1):
        print(f"\n[{i}/{len(CONVERSATION)}] Lead: {msg}")
        result = await send(msg)
        print(f"  → Enfileirado: {result}")
        # Wait longer than the buffer to see response before next message
        if i < len(CONVERSATION):
            print(f"  (aguardando 15s para o bot processar...)")
            await asyncio.sleep(15)

    print("\n─" * 50)
    print("Simulação concluída. Verifique os logs do servidor e o arquivo logs/triage.jsonl")


if __name__ == "__main__":
    asyncio.run(main())
