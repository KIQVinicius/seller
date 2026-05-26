@echo off
REM Script para rodar o demo completo do ImagenAI Board
REM Executa: FastAPI + Dashboard + Teste Mocado

echo.
echo ====================================================================
echo   ImagenAI Board - Demo Completa
echo ====================================================================
echo.

REM Verifica se python está instalado
python --version >nul 2>&1
if errorlevel 1 (
    echo ERRO: Python nao encontrado!
    echo Instale Python em: https://www.python.org/downloads/
    pause
    exit /b 1
)

REM Instala dependências se necessário
echo Verificando dependencias...
pip list | findstr fastapi >nul
if errorlevel 1 (
    echo Instalando dependencias...
    pip install -r requirements.txt
)

echo.
echo ====================================================================
echo   Iniciando Sistema...
echo ====================================================================
echo.
echo [1/3] FastAPI Server
echo [2/3] Dashboard (http://localhost:8001)
echo [3/3] Teste Mocado
echo.

python start_demo.py

echo.
echo Sistema finalizado!
pause
