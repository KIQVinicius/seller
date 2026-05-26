#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PRODUCTION RUNNER — ImagenAI

Sobe os três serviços e abre o dashboard:
  • Board API + Dashboard  → http://localhost:8001
  • Webhook Server (Z-API) → http://localhost:8002
  • Cloudflare Tunnel      → URL pública registrada automaticamente no Z-API

Execute:  python run_production.py
"""

import os
import re
import sys
import time
import signal
import logging
import subprocess
import threading
import webbrowser
import urllib.request
from pathlib import Path

# UTF-8 no console do Windows
if sys.platform == "win32":
    os.system("chcp 65001 > nul 2>&1")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# Carrega .env antes de tudo
from dotenv import load_dotenv, set_key
BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("ImagenAI")

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

PID_FILE = LOG_DIR / "run_production.pid"


def _kill_previous_runner() -> None:
    """Se houver uma instância anterior do runner, mata ela antes de continuar."""
    if not PID_FILE.exists():
        return
    try:
        old_pid = int(PID_FILE.read_text().strip())
        if old_pid == os.getpid():
            return
        subprocess.run(["taskkill", "/F", "/PID", str(old_pid)], capture_output=True)
        logger.info(f"Runner anterior (PID {old_pid}) encerrado")
        time.sleep(1)
    except Exception:
        pass
    finally:
        PID_FILE.unlink(missing_ok=True)


# ── Localiza o cloudflared ─────────────────────────────────────────────────────
_CF_CANDIDATES = [
    BASE_DIR / "cloudflared.exe",
    Path.home() / "Downloads" / "cloudflared-windows-amd64.exe",
    Path.home() / "Downloads" / "cloudflared.exe",
    Path("C:/cloudflared/cloudflared.exe"),
]

def _find_cloudflared() -> Path | None:
    for p in _CF_CANDIDATES:
        if p.is_file():
            return p
    # tenta no PATH
    import shutil
    found = shutil.which("cloudflared")
    return Path(found) if found else None

# ── Gestão de processos ────────────────────────────────────────────────────────
processes: list[tuple[subprocess.Popen, object]] = []


def cleanup(sig=None, frame=None):
    logger.info("Encerrando sistema...")
    PID_FILE.unlink(missing_ok=True)
    for proc, fh in processes:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            fh.close()
        except Exception:
            pass
    sys.exit(0)


signal.signal(signal.SIGINT, cleanup)
signal.signal(signal.SIGTERM, cleanup)


def probe(url: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def kill_port(port: int) -> None:
    """Mata qualquer processo usando a porta especificada (Windows)."""
    try:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True, text=True
        )
        for line in result.stdout.splitlines():
            if f":{port}" in line and ("LISTENING" in line or "LISTEN" in line):
                parts = line.split()
                pid = parts[-1]
                if pid.isdigit() and int(pid) != os.getpid():
                    subprocess.run(["taskkill", "/F", "/PID", pid],
                                   capture_output=True)
                    logger.info(f"Processo {pid} na porta {port} encerrado")
    except Exception as e:
        logger.debug(f"kill_port({port}): {e}")


def run_server(name: str, command: list, health_url: str, slug: str,
               startup_timeout: int = 25) -> subprocess.Popen | None:
    logger.info(f"Iniciando {name}...")
    log_path = LOG_DIR / f"{slug}.log"
    fh = open(log_path, "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(command, stdout=fh, stderr=subprocess.STDOUT,
                            cwd=str(BASE_DIR))
    processes.append((proc, fh))

    deadline = time.time() + startup_timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            logger.error(f"{name} encerrou inesperadamente — veja {log_path}")
            return None
        if probe(health_url):
            logger.info(f"{name} OK — {health_url}")
            return proc
        time.sleep(0.5)

    logger.error(f"{name} não respondeu em {startup_timeout}s — veja {log_path}")
    return None


# ── Cloudflare Tunnel ──────────────────────────────────────────────────────────
def start_cloudflare_tunnel(webhook_port: int = 8002) -> str | None:
    """
    Sobe o cloudflared quick tunnel apontando para o webhook.
    Captura a URL pública, atualiza o .env e registra no Z-API.
    Retorna a URL ou None se falhar.
    """
    cf_bin = _find_cloudflared()
    if not cf_bin:
        logger.warning("[TUNNEL] cloudflared não encontrado — webhook público desativado")
        return None

    logger.info(f"[TUNNEL] Iniciando cloudflared ({cf_bin.name})...")
    log_path = LOG_DIR / "tunnel.log"
    fh = open(log_path, "w", encoding="utf-8", errors="replace")

    proc = subprocess.Popen(
        [str(cf_bin), "tunnel", "--url", f"http://localhost:{webhook_port}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(BASE_DIR),
    )
    processes.append((proc, fh))

    # Lê o output em thread separada e captura a URL
    tunnel_url: list[str] = []
    url_event = threading.Event()

    _CF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)

    def _reader():
        for line in proc.stdout:
            fh.write(line)
            fh.flush()
            m = _CF_URL_RE.search(line)
            if m and not tunnel_url:
                tunnel_url.append(m.group(0))
                url_event.set()

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    # Aguarda URL aparecer (até 30s)
    if not url_event.wait(timeout=30):
        logger.error("[TUNNEL] Timeout — URL não encontrada. Veja logs/tunnel.log")
        return None

    url = tunnel_url[0]
    webhook_url = f"{url}/webhook/messages"
    logger.info(f"[TUNNEL] URL pública: {webhook_url}")

    # Salva no .env
    env_path = BASE_DIR / ".env"
    set_key(str(env_path), "ZAPI_WEBHOOK_URL", webhook_url)
    logger.info("[TUNNEL] .env atualizado com nova URL")

    # Registra no Z-API automaticamente
    _register_zapi_webhook(webhook_url)

    return webhook_url


def _register_zapi_webhook(webhook_url: str) -> None:
    """Chama a API do Z-API para atualizar o webhook de mensagens."""
    try:
        sys.path.insert(0, str(BASE_DIR))
        from integrations.zapi import ZAPIClient
        zapi = ZAPIClient()
        if not (zapi.instance_id and zapi.instance_token):
            logger.warning("[TUNNEL] Z-API sem credenciais — configure ZAPI_INSTANCE_ID e ZAPI_INSTANCE_TOKEN")
            return
        ok = zapi.set_webhook(webhook_url)
        if ok:
            logger.info("[TUNNEL] Z-API webhook registrado com sucesso")
        else:
            logger.warning("[TUNNEL] Z-API retornou erro — verifique manualmente no painel")
    except Exception as e:
        logger.warning(f"[TUNNEL] Falha ao registrar no Z-API: {e}")


# ── Main ───────────────────────────────────────────────────────────────────────
try:
    logger.info("=" * 64)
    logger.info("ImagenAI — Sistema de Atendimento")
    logger.info("=" * 64)

    # 0. Mata runner anterior e libera portas
    _kill_previous_runner()
    PID_FILE.write_text(str(os.getpid()))
    logger.info("Liberando portas 8001 e 8002...")
    kill_port(8001)
    kill_port(8002)
    time.sleep(1)

    # 1. Board API
    board = run_server(
        "Board API + Dashboard",
        [sys.executable, "run_board.py"],
        "http://127.0.0.1:8001/health",
        "board",
    )
    if not board:
        cleanup()

    # 2. Webhook
    webhook = run_server(
        "Webhook Server (Z-API)",
        [sys.executable, "-m", "webhook.app"],
        "http://127.0.0.1:8002/health",
        "webhook",
    )
    if not webhook:
        cleanup()

    # 3. Cloudflare Tunnel — sobe e registra automaticamente no Z-API
    webhook_port = int(os.getenv("ZAPI_WEBHOOK_PORT", "8002"))
    tunnel_url = start_cloudflare_tunnel(webhook_port)

    # Abre o dashboard
    try:
        webbrowser.open("http://localhost:8001")
    except Exception:
        pass

    logger.info("=" * 64)
    logger.info("SISTEMA NO AR")
    logger.info("  Dashboard  : http://localhost:8001")
    logger.info("  Webhook    : http://localhost:8002/webhook/messages")
    if tunnel_url:
        logger.info(f"  Túnel      : {tunnel_url}")
        logger.info("  Z-API      : webhook atualizado automaticamente")
    else:
        logger.warning("  Túnel      : OFFLINE — configure o webhook manualmente")
    logger.info("  Logs       : logs/board.log · logs/webhook.log · logs/tunnel.log")
    logger.info("  Parar      : Ctrl+C")
    logger.info("=" * 64)

    # ── Backup automático do banco de dados (a cada 24h) ──────────────────
    def _backup_loop():
        import shutil
        backup_dir = BASE_DIR / "backups"
        backup_dir.mkdir(exist_ok=True)
        while True:
            time.sleep(86400)   # 24h
            try:
                db_src = BASE_DIR / "board" / "board.db"
                stamp  = time.strftime("%Y%m%d_%H%M%S")
                dest   = backup_dir / f"board_{stamp}.db"
                shutil.copy2(db_src, dest)
                logger.info(f"[BACKUP] board.db → {dest.name}")
                # Mantém apenas os 7 backups mais recentes
                bkps = sorted(backup_dir.glob("board_*.db"), key=lambda p: p.stat().st_mtime)
                for old in bkps[:-7]:
                    old.unlink(missing_ok=True)
                    logger.info(f"[BACKUP] Removido backup antigo: {old.name}")
            except Exception as e:
                logger.warning(f"[BACKUP] Falha: {e}")

    threading.Thread(target=_backup_loop, daemon=True).start()
    logger.info("[BACKUP] Loop de backup automático iniciado (intervalo: 24h)")

    # Mantém vivo e monitora filhos
    while True:
        time.sleep(2)
        for proc, _ in processes:
            if proc.poll() is not None:
                logger.error("Um serviço caiu — encerrando o sistema")
                cleanup()

except KeyboardInterrupt:
    pass
finally:
    cleanup()
