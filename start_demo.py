#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Script que roda TUDO: Board API + Dashboard + Teste Mocado
Execute: python start_demo.py
"""

import subprocess
import time
import webbrowser
import os
import sys
import signal

# Fix para Windows UTF-8
if sys.platform == "win32":
    os.system("chcp 65001 > nul 2>&1")
    sys.stdout.reconfigure(encoding='utf-8')

print("\n" + "🚀 "*20)
print("INICIALIZANDO SISTEMA IMAGENAI DEMO")
print("🚀 "*20 + "\n")

# Guarda referência dos processos
processes = []


def cleanup(sig=None, frame=None):
    """Encerra todos os processos ao sair."""
    print("\n\n⏹️  Encerrando sistema...")
    for p in processes:
        try:
            p.terminate()
        except:
            pass
    sys.exit(0)


# Registra handler para Ctrl+C
signal.signal(signal.SIGINT, cleanup)
signal.signal(signal.SIGTERM, cleanup)

try:
    # ─────────────────────────────────────────────────────────────
    # 1. INICIA O FASTAPI SERVER
    # ─────────────────────────────────────────────────────────────
    print("1️⃣  Iniciando FastAPI Server...")
    print("   Comando: python run_board.py\n")

    server_process = subprocess.Popen(
        [sys.executable, "run_board.py"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    processes.append(server_process)

    # Aguarda server iniciar
    print("⏳  Aguardando server responder...")
    time.sleep(3)

    # ─────────────────────────────────────────────────────────────
    # 2. ABRE O DASHBOARD NO BROWSER
    # ─────────────────────────────────────────────────────────────
    print("\n2️⃣  Abrindo Dashboard no navegador...")
    dashboard_url = "http://localhost:8001"

    try:
        webbrowser.open(dashboard_url)
        print(f"   ✅ Dashboard: {dashboard_url}\n")
    except Exception as e:
        print(f"   ⚠️  Não foi possível abrir o navegador automaticamente.")
        print(f"   Acesse manualmente: {dashboard_url}\n")

    time.sleep(2)

    # ─────────────────────────────────────────────────────────────
    # 3. INICIA O TESTE MOCADO
    # ─────────────────────────────────────────────────────────────
    print("3️⃣  Iniciando teste com dados mocados...")
    print("   Simula: clientes → agentes → board → uploads → ajustes\n")

    test_process = subprocess.Popen(
        [sys.executable, "test_mock_flow.py"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    processes.append(test_process)

    # ─────────────────────────────────────────────────────────────
    # 4. EXIBE OUTPUT DO TESTE EM TEMPO REAL
    # ─────────────────────────────────────────────────────────────
    print("📺 SAÍDA DO TESTE EM TEMPO REAL:\n")
    print("=" * 70)

    for line in test_process.stdout:
        print(line.rstrip())

    test_process.wait()

    # ─────────────────────────────────────────────────────────────
    # 5. TESTE FINALIZADO
    # ─────────────────────────────────────────────────────────────
    print("=" * 70)
    print("\n✅ TESTE CONCLUÍDO!")
    print("\n💡 O server continua rodando. Você pode:")
    print("   • Ir ao dashboard e interagir com os cards")
    print("   • Criar novos cards manualmente")
    print("   • Fazer upload de imagens")
    print("   • Testar ajustes")
    print("\n🌐 Dashboard: http://localhost:8001")
    print("\nPressione Ctrl+C para encerrar o servidor.\n")

    # Mantém o server rodando
    server_process.wait()

except KeyboardInterrupt:
    pass
finally:
    cleanup()
