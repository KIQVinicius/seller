#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
setup_autostart.py — Registra o ImagenAI no Task Scheduler do Windows.

O sistema vai:
  • Iniciar automaticamente junto com o Windows (logon)
  • Reiniciar automaticamente se cair (até 3 tentativas, intervalo de 1 min)

Execute UMA VEZ como administrador:
    python setup_autostart.py

Para remover:
    python setup_autostart.py --remove
"""

import sys
import subprocess
from pathlib import Path

TASK_NAME   = "ImagenAI_Atendimento"
BASE_DIR    = Path(__file__).parent
PYTHON_EXE  = sys.executable
SCRIPT      = str(BASE_DIR / "start.py")
WORKING_DIR = str(BASE_DIR)


def register():
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>ImagenAI — Sistema de Atendimento WhatsApp</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
    </LogonTrigger>
  </Triggers>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions>
    <Exec>
      <Command>{PYTHON_EXE}</Command>
      <Arguments>"{SCRIPT}"</Arguments>
      <WorkingDirectory>{WORKING_DIR}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>"""

    xml_path = BASE_DIR / "_task.xml"
    xml_path.write_text(xml, encoding="utf-16")

    result = subprocess.run(
        ["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(xml_path), "/F"],
        capture_output=True, text=True
    )
    xml_path.unlink(missing_ok=True)

    if result.returncode == 0:
        print(f"✅ Tarefa '{TASK_NAME}' registrada com sucesso!")
        print("   O sistema vai iniciar automaticamente no próximo logon.")
    else:
        print(f"❌ Erro ao registrar tarefa:\n{result.stderr}")
        print("   Execute este script como Administrador.")


def remove():
    result = subprocess.run(
        ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
        capture_output=True, text=True
    )
    if result.returncode == 0:
        print(f"✅ Tarefa '{TASK_NAME}' removida.")
    else:
        print(f"❌ Erro: {result.stderr}")


if __name__ == "__main__":
    if "--remove" in sys.argv:
        remove()
    else:
        register()
