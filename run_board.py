#!/usr/bin/env python3
"""
Rodador simples do board local.
Acesse em: http://localhost:8001
"""

from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")

import uvicorn
from board.app import app

if __name__ == "__main__":
    print("\n" + "="*60)
    print("[ImagenAI Board] Rodando em http://localhost:8001")
    print("="*60 + "\n")

    uvicorn.run(app, host="127.0.0.1", port=8001, log_level="info")
