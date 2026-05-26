import os
import base64
import mimetypes
import asyncio
import httpx
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

BASE_URL = "https://api.z-api.io/instances/{instance_id}/token/{instance_token}"


class ZAPIClient:
    def __init__(self):
        self.instance_id    = os.getenv("ZAPI_INSTANCE_ID", "")
        # aceita tanto ZAPI_TOKEN quanto ZAPI_INSTANCE_TOKEN no .env
        self.instance_token = os.getenv("ZAPI_INSTANCE_TOKEN") or os.getenv("ZAPI_TOKEN", "")
        self.client_token   = os.getenv("ZAPI_CLIENT_TOKEN", "")
        self.base = BASE_URL.format(
            instance_id=self.instance_id,
            instance_token=self.instance_token,
        )

    def _headers(self) -> dict:
        return {"Client-Token": self.client_token, "Content-Type": "application/json"}

    async def send_text(self, phone: str, message: str) -> bool:
        """Envia mensagem de texto. phone no formato '5511999999999'."""
        url = f"{self.base}/send-text"
        payload = {"phone": phone, "message": message}
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.post(url, json=payload, headers=self._headers())
                resp.raise_for_status()
                logger.info("Z-API sent to %s | status %s", phone, resp.status_code)
                return True
        except Exception as exc:
            logger.error("Z-API error sending to %s: %s", phone, exc)
            return False

    async def _send_typing(self, phone: str) -> None:
        """Ativa o indicador 'digitando...' no WhatsApp do cliente."""
        url = f"{self.base}/send-typing"
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                await client.post(url, json={"phone": phone}, headers=self._headers())
        except Exception:
            pass  # não é crítico se falhar

    async def _stop_typing(self, phone: str) -> None:
        """Para o indicador de digitação."""
        url = f"{self.base}/stop-typing"
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                await client.post(url, json={"phone": phone}, headers=self._headers())
        except Exception:
            pass

    async def send_image(self, phone: str, image_url: str, caption: str = "") -> bool:
        """Envia imagem via URL. caption opcional aparece abaixo da imagem."""
        url = f"{self.base}/send-image"
        payload = {"phone": phone, "image": image_url, "caption": caption}
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(url, json=payload, headers=self._headers())
                resp.raise_for_status()
                logger.info("Z-API image sent to %s | status %s", phone, resp.status_code)
                return True
        except Exception as exc:
            logger.error("Z-API error sending image to %s: %s", phone, exc)
            return False

    async def send_image_file(self, phone: str, file_path: str, caption: str = "") -> bool:
        """
        Envia uma imagem a partir de um ARQUIVO LOCAL (codificada em base64).
        Não exige que o arquivo esteja hospedado em uma URL pública.
        """
        try:
            path = Path(file_path)
            if not path.is_file():
                logger.error("Z-API: arquivo de imagem inexistente: %s", file_path)
                return False
            mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
            b64 = base64.b64encode(path.read_bytes()).decode("ascii")
            data_uri = f"data:{mime};base64,{b64}"
            return await self.send_image(phone, data_uri, caption)
        except Exception as exc:
            logger.error("Z-API error sending image file %s: %s", file_path, exc)
            return False

    async def download_image(self, image_url: str) -> bytes | None:
        """Baixa imagem de uma URL (pode ser URL do Z-API ou qualquer outra)."""
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                resp = await client.get(image_url, headers=self._headers())
                resp.raise_for_status()
                return resp.content
        except Exception as exc:
            logger.error("Z-API error downloading image %s: %s", image_url, exc)
            return None

    def set_webhook(self, webhook_url: str) -> bool:
        """Atualiza o webhook de mensagens no painel Z-API (síncrono)."""
        url = f"{self.base}/update-webhook-received"
        try:
            resp = httpx.put(url, json={"value": webhook_url}, headers=self._headers(), timeout=10)
            body = resp.text[:100]
            ok = resp.status_code < 300 and '"error"' not in body
            logger.info("Z-API webhook atualizado → %s | status %s | %s", webhook_url, resp.status_code, body)
            return ok
        except Exception as exc:
            logger.warning("Z-API set_webhook falhou: %s", exc)
            return False

    async def get_chats(self, page: int = 1, page_size: int = 100) -> list:
        """Retorna lista de chats recentes da instância Z-API."""
        url = f"{self.base}/chats"
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(
                    url,
                    params={"page": page, "pageSize": page_size},
                    headers=self._headers(),
                )
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, list):
                    return data
                if isinstance(data, dict):
                    return data.get("value", data.get("chats", []))
                return []
        except Exception as exc:
            logger.error("Z-API error getting chats: %s", exc)
            return []

    async def get_chat_messages(self, phone: str, page: int = 1, page_size: int = 20) -> list:
        """Retorna mensagens recentes de um chat específico."""
        url = f"{self.base}/chats/{phone}/messages"
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(
                    url,
                    params={"page": page, "pageSize": page_size},
                    headers=self._headers(),
                )
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, list):
                    return data
                if isinstance(data, dict):
                    return data.get("value", data.get("messages", []))
                return []
        except Exception as exc:
            logger.error("Z-API error getting messages for %s: %s", phone, exc)
            return []

    async def send_with_typing(self, phone: str, message: str, delay_ms: int = 1500) -> bool:
        """
        Simula digitação real:
        1. Ativa 'digitando...' no WhatsApp
        2. Aguarda proporcional ao tamanho da mensagem (mínimo delay_ms)
        3. Para a digitação e envia o texto
        """
        # Tempo de digitação: ~60 chars/s, limitado entre delay_ms e 6s
        chars = len(message)
        typing_secs = max(delay_ms / 1000, min(chars / 60, 6.0))

        await self._send_typing(phone)
        await asyncio.sleep(typing_secs)
        await self._stop_typing(phone)

        return await self.send_text(phone, message)
