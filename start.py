#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
start.py — Inicialização robusta do ImagenAI

CHECKLIST AUTOMÁTICO (executado em ordem):
  [1] Mata processos anteriores e libera portas
  [2] Verifica e inicia o Ollama
  [3] Confirma que o modelo gemma4 está disponível
  [4] Testa inferência real do LLM
  [5] Inicia Board API  (porta 8001) e aguarda /health
  [6] Inicia Webhook    (porta 8002) e aguarda /health
  [7] Inicia túnel Cloudflare e captura URL pública
  [8] Registra webhook no Z-API
  [9] Relatório final — sistema pronto para receber mensagens

Use SEMPRE este script para subir o sistema.
Ele nunca pressupõe que nada está rodando.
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
import urllib.error
from pathlib import Path

# ── UTF-8 no Windows ───────────────────────────────────────────────────────
if sys.platform == "win32":
    os.system("chcp 65001 > nul 2>&1")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from dotenv import load_dotenv, set_key

BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")

# ── Logging ────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("START")

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

BACKUP_DIR = BASE_DIR / "backups"
BACKUP_DIR.mkdir(exist_ok=True)

# ── Config ─────────────────────────────────────────────────────────────────
OLLAMA_MODEL   = os.getenv("OLLAMA_MODEL_FAST", "gemma4")
BOARD_PORT     = 8001
WEBHOOK_PORT   = 8002
OLLAMA_PORT    = 11434
STARTUP_TIMEOUT = 30   # segundos para cada serviço responder ao health check

# Candidatos para o executável do Ollama
_OLLAMA_PATHS = [
    Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe",
    Path("C:/Program Files/Ollama/ollama.exe"),
    Path("C:/ollama/ollama.exe"),
]

# ── Processos gerenciados ──────────────────────────────────────────────────
_procs: list[tuple[subprocess.Popen, object]] = []          # todos (para cleanup)
_critical_procs: list[tuple[subprocess.Popen, object]] = [] # apenas serviços críticos (board + webhook)


def cleanup(sig=None, frame=None):
    logger.info("Encerrando sistema...")
    for proc, fh in _procs:
        try:
            proc.terminate()
            proc.wait(timeout=4)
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


signal.signal(signal.SIGINT,  cleanup)
signal.signal(signal.SIGTERM, cleanup)


# ══════════════════════════════════════════════════════════════════════════
# UTILITÁRIOS
# ══════════════════════════════════════════════════════════════════════════

def step(n: int, total: int, msg: str):
    bar = "█" * n + "░" * (total - n)
    logger.info(f"[{bar}] Passo {n}/{total} — {msg}")


def ok(msg: str):
    logger.info(f"  ✅ {msg}")


def warn(msg: str):
    logger.warning(f"  ⚠️  {msg}")


def fail(msg: str):
    logger.error(f"  ❌ {msg}")


def probe_http(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def wait_for(url: str, timeout: int = STARTUP_TIMEOUT, label: str = "") -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if probe_http(url):
            return True
        time.sleep(0.8)
    return False


def kill_port(port: int) -> bool:
    """Mata processo usando a porta especificada. Retorna True se matou algum."""
    killed = False
    try:
        result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True)
        for line in result.stdout.splitlines():
            if f":{port}" in line and ("LISTENING" in line or "LISTEN" in line):
                parts = line.split()
                pid = parts[-1]
                if pid.isdigit() and int(pid) != os.getpid():
                    subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
                    killed = True
    except Exception:
        pass
    return killed


def kill_by_name(*names: str) -> int:
    """Mata processos pelo nome. Retorna quantidade morta."""
    count = 0
    for name in names:
        try:
            result = subprocess.run(
                ["taskkill", "/F", "/IM", f"{name}.exe"],
                capture_output=True, text=True
            )
            if "SUCCESS" in result.stdout or "ÊXITO" in result.stdout:
                count += 1
        except Exception:
            pass
    return count


def find_ollama() -> Path | None:
    import shutil
    found = shutil.which("ollama")
    if found:
        return Path(found)
    for p in _OLLAMA_PATHS:
        if p.is_file():
            return p
    return None


def start_service(name: str, command: list, health_url: str, slug: str,
                  timeout: int = STARTUP_TIMEOUT) -> subprocess.Popen | None:
    log_path = LOG_DIR / f"{slug}.log"
    fh = open(log_path, "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(command, stdout=fh, stderr=subprocess.STDOUT,
                            cwd=str(BASE_DIR))
    _procs.append((proc, fh))
    _critical_procs.append((proc, fh))  # board e webhook são críticos

    # Registra no supervisor pra auto-restart
    _services[slug] = {
        "name":          name,
        "cmd":           command,
        "health":        health_url,
        "slug":          slug,
        "proc":          proc,
        "restart_times": [],
        "port":          None,  # preenchido pelos chamadores se aplicável
    }

    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            fail(f"{name} encerrou inesperadamente. Veja: {log_path}")
            return None
        if probe_http(health_url):
            return proc
        time.sleep(0.6)

    fail(f"{name} não respondeu em {timeout}s. Veja: {log_path}")
    return None


# ── Supervisor / auto-healing ───────────────────────────────────────────────
_services: dict[str, dict] = {}   # slug → {cmd, health, proc, restart_times, port}


def _restart_service(slug: str, reason: str) -> bool:
    """Mata e reinicia o serviço com o slug indicado. Retorna True se subiu."""
    svc = _services.get(slug)
    if not svc:
        logger.error(f"[SUPER] serviço desconhecido: {slug}")
        return False

    now = time.time()
    # Mantém só restarts dos últimos 60s
    svc["restart_times"] = [t for t in svc["restart_times"] if now - t < 60]
    if len(svc["restart_times"]) >= 5:
        logger.error(f"[SUPER] {svc['name']} em crash-loop "
                     f"({len(svc['restart_times'])}x/min) — esperando 30s")
        time.sleep(30)
    svc["restart_times"].append(now)

    logger.warning(f"[SUPER] {svc['name']} caído ({reason}) — reiniciando "
                   f"(tentativa #{len(svc['restart_times'])} no último minuto)")

    # Mata processo + porta (caso seja zombi)
    proc = svc.get("proc")
    if proc:
        try: proc.kill()
        except Exception: pass
        try: proc.wait(timeout=3)
        except Exception: pass
    if svc.get("port"):
        kill_port(svc["port"])
    time.sleep(1)

    # Sobe novo (modo append no log pra preservar histórico de crashes)
    try:
        log_path = LOG_DIR / f"{svc['slug']}.log"
        fh = open(log_path, "a", encoding="utf-8", errors="replace")
        fh.write(f"\n\n===== RESTART {time.strftime('%Y-%m-%d %H:%M:%S')} ({reason}) =====\n")
        fh.flush()
        new_proc = subprocess.Popen(svc["cmd"], stdout=fh,
                                    stderr=subprocess.STDOUT, cwd=str(BASE_DIR))
        svc["proc"] = new_proc
        _procs.append((new_proc, fh))
    except Exception as e:
        logger.error(f"[SUPER] Falha ao subir {svc['name']}: {e}")
        return False

    # Aguarda health voltar (até 30s)
    deadline = time.time() + 30
    while time.time() < deadline:
        if new_proc.poll() is not None:
            logger.error(f"[SUPER] {svc['name']} morreu durante restart — veja logs/{svc['slug']}.log")
            return False
        if probe_http(svc["health"], timeout=2):
            logger.info(f"[SUPER] ✅ {svc['name']} restaurado")
            return True
        time.sleep(1)
    logger.error(f"[SUPER] {svc['name']} não respondeu em 30s após restart")
    return False


def _supervisor_loop():
    """Monitora board + webhook + ollama e reinicia o que cair."""
    # Falhas consecutivas por serviço (pra dar tolerância antes de reiniciar)
    failures: dict[str, int] = {}

    while True:
        time.sleep(8)
        for slug, svc in list(_services.items()):
            proc = svc["proc"]
            reason = None

            # 1. Processo morto?
            if proc and proc.poll() is not None:
                reason = f"processo encerrado (exit={proc.poll()})"

            # 2. Health HTTP falhando? (detecta porta zumbi)
            elif not probe_http(svc["health"], timeout=4):
                failures[slug] = failures.get(slug, 0) + 1
                if failures[slug] >= 3:   # 3 falhas = ~24s sem responder
                    reason = f"health falhou {failures[slug]}x"
            else:
                failures[slug] = 0

            if reason:
                failures[slug] = 0
                ok_ = _restart_service(slug, reason)
                if not ok_:
                    # Falhou em restaurar — tenta de novo em 30s
                    time.sleep(20)

        # Ollama (watchdog separado, mais simples)
        if not probe_http(f"http://localhost:{OLLAMA_PORT}/api/tags", timeout=3):
            failures["ollama"] = failures.get("ollama", 0) + 1
            if failures["ollama"] >= 3:
                logger.warning(f"[SUPER] Ollama não responde — tentando subir novamente")
                try:
                    passo2_ollama()
                    failures["ollama"] = 0
                except Exception as e:
                    logger.error(f"[SUPER] Falha ao restaurar Ollama: {e}")
        else:
            failures["ollama"] = 0


# ══════════════════════════════════════════════════════════════════════════
# PASSOS DO CHECKLIST
# ══════════════════════════════════════════════════════════════════════════

def passo1_limpar():
    """Mata tudo que pode estar travado e libera portas."""
    step(1, 9, "Limpando processos e portas antigas")

    # Mata processos pelo nome
    n = kill_by_name("cloudflared", "cloudflared-windows-amd64")
    if n:
        ok(f"cloudflared encerrado ({n})")

    # Libera portas dos serviços (sem matar Ollama ainda)
    for port in (BOARD_PORT, WEBHOOK_PORT):
        if kill_port(port):
            ok(f"Porta {port} liberada")

    # Procura processos Python rodando run_production ou run_board ou webhook
    try:
        result = subprocess.run(
            ["wmic", "process", "where",
             "name='python.exe' or name='python3.exe'",
             "get", "processid,commandline"],
            capture_output=True, text=True, timeout=10
        )
        our_keywords = ["run_production", "run_board", "webhook.app", "start.py"]
        for line in result.stdout.splitlines():
            if any(kw in line for kw in our_keywords):
                m = re.search(r'\d+', line.split()[-1] if line.split() else "")
                if m:
                    pid = m.group()
                    if pid != str(os.getpid()):
                        subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
                        ok(f"Processo Python anterior encerrado (PID {pid})")
    except Exception:
        pass

    time.sleep(1.5)
    ok("Ambiente limpo")


def passo2_ollama():
    """Verifica se o Ollama está rodando; sobe se necessário."""
    step(2, 9, "Verificando Ollama (LLM local)")

    # Já está respondendo?
    if probe_http(f"http://localhost:{OLLAMA_PORT}/api/tags", timeout=3):
        ok("Ollama já está rodando")
        return True

    # Verifica se o processo existe mas não responde (travado)
    result = subprocess.run(
        ["netstat", "-ano"], capture_output=True, text=True
    )
    port_in_use = any(f":{OLLAMA_PORT}" in l for l in result.stdout.splitlines())
    if port_in_use:
        warn("Ollama travado na porta — matando e reiniciando")
        kill_by_name("ollama")
        kill_port(OLLAMA_PORT)
        time.sleep(2)

    # Localiza o executável
    ollama_bin = find_ollama()
    if not ollama_bin:
        fail("Ollama não encontrado. Instale em: https://ollama.com/download")
        fail("O sistema NÃO pode iniciar sem o Ollama.")
        sys.exit(1)

    ok(f"Encontrado: {ollama_bin}")
    logger.info("  Iniciando Ollama...")

    fh = open(LOG_DIR / "ollama.log", "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [str(ollama_bin)],
        stdout=fh, stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    _procs.append((proc, fh))

    # Aguarda API responder (até 30s)
    if wait_for(f"http://localhost:{OLLAMA_PORT}/api/tags", timeout=30, label="Ollama"):
        ok("Ollama iniciado e respondendo")
        return True
    else:
        fail("Ollama não respondeu em 30s")
        sys.exit(1)


def passo3_modelo():
    """Verifica se o modelo está disponível; baixa se necessário."""
    step(3, 9, f"Verificando modelo {OLLAMA_MODEL}")

    try:
        with urllib.request.urlopen(
            f"http://localhost:{OLLAMA_PORT}/api/tags", timeout=5
        ) as r:
            import json
            data = json.loads(r.read())
            models = [m["name"] for m in data.get("models", [])]
    except Exception as e:
        fail(f"Não foi possível listar modelos: {e}")
        sys.exit(1)

    # Verifica nome exato ou prefixo
    model_ok = any(
        m == OLLAMA_MODEL or m.startswith(OLLAMA_MODEL.split(":")[0])
        for m in models
    )

    if model_ok:
        ok(f"Modelo disponível: {OLLAMA_MODEL}")
        return True

    warn(f"Modelo {OLLAMA_MODEL} não encontrado. Modelos disponíveis: {models}")
    logger.info(f"  Baixando {OLLAMA_MODEL} (pode demorar alguns minutos)...")

    ollama_bin = find_ollama()
    result = subprocess.run(
        [str(ollama_bin), "pull", OLLAMA_MODEL],
        capture_output=False,  # mostra progresso no terminal
        timeout=600,
    )
    if result.returncode == 0:
        ok(f"Modelo {OLLAMA_MODEL} baixado com sucesso")
        return True
    else:
        fail(f"Falha ao baixar {OLLAMA_MODEL}")
        sys.exit(1)


def passo4_testar_llm():
    """Faz uma inferência real para confirmar que o LLM responde."""
    step(4, 9, "Testando inferência do LLM (warm-up)")

    import json
    payload = json.dumps({
        "model": OLLAMA_MODEL,
        "messages": [{"role": "user", "content": "oi"}],
        "stream": False,
        "think": False,
        "options": {"num_predict": 10, "temperature": 0.1},
    }).encode()

    req = urllib.request.Request(
        f"http://localhost:{OLLAMA_PORT}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read())
            content = (data.get("message") or {}).get("content", "")
            if content:
                ok(f"LLM respondeu ({len(content)} chars) — OK")
                return True
            else:
                warn("LLM retornou resposta vazia — continuando mesmo assim")
                return True
    except Exception as e:
        fail(f"Inferência falhou: {e}")
        warn("Continuando sem confirmação do LLM — pode haver instabilidade")
        return False


def passo5_board():
    """Inicia o Board API."""
    step(5, 9, "Iniciando Board API (porta 8001)")

    kill_port(BOARD_PORT)
    time.sleep(0.5)

    proc = start_service(
        "Board API",
        [sys.executable, "run_board.py"],
        f"http://127.0.0.1:{BOARD_PORT}/health",
        "board",
    )
    if proc:
        _services["board"]["port"] = BOARD_PORT
        ok(f"Board API OK — http://localhost:{BOARD_PORT}")
        return True
    sys.exit(1)


def passo6_webhook():
    """Inicia o Webhook Server."""
    step(6, 9, "Iniciando Webhook Server (porta 8002)")

    kill_port(WEBHOOK_PORT)
    time.sleep(0.5)

    proc = start_service(
        "Webhook",
        [sys.executable, "-m", "webhook.app"],
        f"http://127.0.0.1:{WEBHOOK_PORT}/health",
        "webhook",
    )
    if proc:
        _services["webhook"]["port"] = WEBHOOK_PORT
        # Verifica detalhes do health
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{WEBHOOK_PORT}/health", timeout=3
            ) as r:
                import json
                h = json.loads(r.read())
                pipeline = h.get("pipeline", "?")
                ollama_ok = h.get("ollama_ok", "?")
                ok(f"Webhook OK — pipeline: {pipeline} | ollama: {ollama_ok}")
        except Exception:
            ok("Webhook OK")
        return True
    sys.exit(1)


def passo7_tunnel():
    """Inicia o túnel Cloudflare e captura a URL pública."""
    step(7, 9, "Iniciando túnel Cloudflare")

    _CF_CANDIDATES = [
        BASE_DIR / "cloudflared.exe",
        BASE_DIR / "cloudflared-windows-amd64.exe",
        Path.home() / "Downloads" / "cloudflared-windows-amd64.exe",
        Path.home() / "Downloads" / "cloudflared.exe",
        Path("C:/cloudflared/cloudflared.exe"),
    ]

    import shutil
    cf_bin = shutil.which("cloudflared")
    cf_bin = Path(cf_bin) if cf_bin else None
    if not cf_bin:
        for p in _CF_CANDIDATES:
            if p.is_file():
                cf_bin = p
                break

    if not cf_bin:
        warn("cloudflared não encontrado — webhook público OFFLINE")
        warn("Baixe em: https://github.com/cloudflare/cloudflared/releases")
        return None

    fh = open(LOG_DIR / "tunnel.log", "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [str(cf_bin), "tunnel", "--url", f"http://localhost:{WEBHOOK_PORT}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
        cwd=str(BASE_DIR),
    )
    _procs.append((proc, fh))

    tunnel_url: list[str] = []
    url_event = threading.Event()
    _CF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)

    def _reader():
        for line in proc.stdout:
            fh.write(line); fh.flush()
            m = _CF_URL_RE.search(line)
            if m and not tunnel_url:
                tunnel_url.append(m.group(0))
                url_event.set()

    threading.Thread(target=_reader, daemon=True).start()

    if not url_event.wait(timeout=35):
        warn("Cloudflare não retornou URL em 35s — verifique logs/tunnel.log")
        return None

    url = tunnel_url[0]
    ok(f"Túnel ativo: {url}")
    return url


def passo8_zapi(webhook_url: str | None):
    """Registra o webhook no Z-API."""
    step(8, 9, "Registrando webhook no Z-API")

    if not webhook_url:
        warn("Sem URL de túnel — pulando registro no Z-API")
        warn("Configure o webhook manualmente no painel Z-API")
        return

    full_url = f"{webhook_url}/webhook/messages"

    # Atualiza .env
    env_path = BASE_DIR / ".env"
    set_key(str(env_path), "ZAPI_WEBHOOK_URL", full_url)

    try:
        sys.path.insert(0, str(BASE_DIR))
        from integrations.zapi import ZAPIClient
        zapi = ZAPIClient()
        if not (zapi.instance_id and zapi.instance_token):
            warn("Z-API sem credenciais — configure ZAPI_INSTANCE_ID e ZAPI_INSTANCE_TOKEN no .env")
            return

        result = zapi.set_webhook(full_url)
        if result:
            ok(f"Z-API webhook registrado: {full_url}")
        else:
            warn("Z-API retornou erro — verifique manualmente no painel")
    except Exception as e:
        warn(f"Falha ao registrar no Z-API: {e}")


def passo9_relatorio(tunnel_url: str | None):
    """Imprime relatório final e abre o dashboard."""
    step(9, 9, "Verificação final")

    board_ok   = probe_http(f"http://127.0.0.1:{BOARD_PORT}/health")
    webhook_ok = probe_http(f"http://127.0.0.1:{WEBHOOK_PORT}/health")
    ollama_ok  = probe_http(f"http://localhost:{OLLAMA_PORT}/api/tags")

    # Backup imediato do banco ao iniciar
    try:
        import shutil, datetime as _dt
        db_src = BASE_DIR / "board" / "board.db"
        if db_src.exists():
            stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            shutil.copy2(db_src, BACKUP_DIR / f"board_{stamp}.db")
            # Mantém 7 backups
            bkps = sorted(BACKUP_DIR.glob("board_*.db"), key=lambda p: p.stat().st_mtime)
            for old in bkps[:-7]:
                old.unlink(missing_ok=True)
            ok("Backup do banco realizado")
    except Exception as e:
        warn(f"Backup falhou: {e}")

    print()
    print("=" * 60)
    print("  IMAGEMAI — SISTEMA NO AR")
    print("=" * 60)
    print(f"  Board API   : {'✅' if board_ok   else '❌'}  http://localhost:{BOARD_PORT}")
    print(f"  Webhook     : {'✅' if webhook_ok else '❌'}  http://localhost:{WEBHOOK_PORT}")
    print(f"  Ollama LLM  : {'✅' if ollama_ok  else '❌'}  http://localhost:{OLLAMA_PORT}")
    if tunnel_url:
        print(f"  Túnel       : ✅  {tunnel_url}/webhook/messages")
        print(f"  Z-API       : ✅  webhook atualizado")
    else:
        print(f"  Túnel       : ❌  offline (configure webhook manualmente)")
    print(f"  Logs        : logs/board.log · logs/webhook.log · logs/tunnel.log")
    print(f"  Parar       : Ctrl+C")
    print("=" * 60)

    if not (board_ok and webhook_ok and ollama_ok):
        print()
        fail("Um ou mais serviços não estão saudáveis — verifique os logs acima")
    else:
        print()
        ok("Todos os serviços saudáveis — pronto para receber mensagens! 🚀")

    try:
        webbrowser.open(f"http://localhost:{BOARD_PORT}")
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════

def main():
    print()
    print("╔══════════════════════════════════════════════════════════╗")
    print("║        ImagenAI — Startup com checklist completo        ║")
    print("╚══════════════════════════════════════════════════════════╝")
    print()

    passo1_limpar()
    passo2_ollama()
    passo3_modelo()
    passo4_testar_llm()
    passo5_board()
    passo6_webhook()
    tunnel_url = passo7_tunnel()
    passo8_zapi(tunnel_url)
    passo9_relatorio(tunnel_url)

    # Backup automático a cada 24h
    def _backup_loop():
        import shutil, datetime as _dt
        while True:
            time.sleep(86400)
            try:
                db_src = BASE_DIR / "board" / "board.db"
                stamp  = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
                shutil.copy2(db_src, BACKUP_DIR / f"board_{stamp}.db")
                bkps = sorted(BACKUP_DIR.glob("board_*.db"), key=lambda p: p.stat().st_mtime)
                for old in bkps[:-7]:
                    old.unlink(missing_ok=True)
                logger.info(f"[BACKUP] board_{stamp}.db salvo")
            except Exception as e:
                logger.warning(f"[BACKUP] Falha: {e}")

    threading.Thread(target=_backup_loop, daemon=True).start()

    # Auto-restart do tunnel Cloudflare (não é crítico — sistema continua sem ele)
    _tunnel_state = {"url": None, "proc": None, "fh": None}

    def _tunnel_watchdog():
        import shutil as _sh
        _CF_CANDS = [
            BASE_DIR / "cloudflared.exe",
            BASE_DIR / "cloudflared-windows-amd64.exe",
            Path.home() / "Downloads" / "cloudflared-windows-amd64.exe",
            Path.home() / "Downloads" / "cloudflared.exe",
            Path("C:/cloudflared/cloudflared.exe"),
        ]
        cf_bin = _sh.which("cloudflared")
        cf_bin = Path(cf_bin) if cf_bin else None
        if not cf_bin:
            for p in _CF_CANDS:
                if p.is_file():
                    cf_bin = p; break
        if not cf_bin:
            return  # sem cloudflared, não monitora

        _CF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)

        while True:
            time.sleep(5)
            proc = _tunnel_state.get("proc")
            if proc and proc.poll() is None:
                continue  # tunnel vivo

            # Tunnel caiu ou nunca foi iniciado — reinicia
            logger.warning("[TUNNEL] Tunnel caiu — reiniciando...")
            try:
                if proc:
                    try: proc.kill()
                    except: pass
                fh = open(LOG_DIR / "tunnel.log", "w", encoding="utf-8", errors="replace")
                new_proc = subprocess.Popen(
                    [str(cf_bin), "tunnel", "--url", f"http://localhost:{WEBHOOK_PORT}"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", cwd=str(BASE_DIR),
                )
                _tunnel_state["proc"] = new_proc
                _tunnel_state["fh"] = fh
                _procs.append((new_proc, fh))

                # Captura a nova URL
                for line in new_proc.stdout:
                    fh.write(line); fh.flush()
                    m = _CF_URL_RE.search(line)
                    if m:
                        new_url = m.group(0)
                        _tunnel_state["url"] = new_url
                        full_url = f"{new_url}/webhook/messages"
                        logger.info(f"[TUNNEL] Novo túnel: {new_url}")
                        # Atualiza Z-API
                        try:
                            sys.path.insert(0, str(BASE_DIR))
                            from integrations.zapi import ZAPIClient as _ZC
                            _zc = _ZC()
                            if _zc.instance_id and _zc.instance_token:
                                _zc.set_webhook(full_url)
                                logger.info(f"[TUNNEL] Z-API atualizado → {full_url}")
                        except Exception as _e:
                            logger.warning(f"[TUNNEL] Falha ao atualizar Z-API: {_e}")
                        break
            except Exception as _e:
                logger.error(f"[TUNNEL] Falha ao reiniciar: {_e}")
                time.sleep(30)

    threading.Thread(target=_tunnel_watchdog, daemon=True).start()

    # Supervisor — reinicia board/webhook/ollama caídos em vez de derrubar
    logger.info("[SUPER] Supervisor ativo — board, webhook e ollama serão auto-reiniciados se caírem.")
    try:
        _supervisor_loop()
    except KeyboardInterrupt:
        raise
    except Exception as e:
        logger.error(f"[SUPER] Loop morreu: {e} — reiniciando supervisor")
        time.sleep(5)
        _supervisor_loop()  # reentra


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    finally:
        cleanup()
