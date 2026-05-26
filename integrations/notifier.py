import os
import logging
import httpx

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"


class TelegramNotifier:
    def __init__(self):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID", "")

    def _enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    async def send(self, text: str):
        if not self._enabled():
            logger.warning("Telegram not configured — skipping notification")
            return
        url = TELEGRAM_API.format(token=self.token)
        payload = {"chat_id": self.chat_id, "text": text, "parse_mode": "Markdown"}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(url, json=payload)
                resp.raise_for_status()
        except Exception as exc:
            logger.error("Telegram notify error: %s", exc)

    async def notify_hot_lead(self, phone: str, lead_data: dict):
        name = lead_data.get("name", "desconhecido")
        sector = lead_data.get("sector") or lead_data.get("setor_cnae", "—")
        erp = lead_data.get("erp", "—")
        pain = lead_data.get("pain", "—")
        revenue = lead_data.get("revenue", "—")

        # CNPJ enriched fields
        razao = lead_data.get("razao_social", "")
        porte = lead_data.get("porte", "")
        municipio = lead_data.get("municipio", "")
        cnpj = lead_data.get("cnpj", "")
        situacao = lead_data.get("situacao", "")

        cnpj_block = ""
        if cnpj:
            cnpj_block = (
                f"\n🏢 {razao}\n"
                f"📋 CNPJ: `{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}`\n"
                f"📊 Porte: {porte} | Situação: {situacao}\n"
                f"📍 {municipio}"
            )

        text = (
            f"🔥 *LEAD QUENTE*\n"
            f"📱 `{phone}`\n"
            f"👤 {name}"
            f"{cnpj_block}\n"
            f"🏭 Setor: {sector}\n"
            f"💰 Faturamento: {revenue}\n"
            f"🖥️ ERP: {erp}\n"
            f"😣 Dor: {pain}"
        )
        await self.send(text)

    async def notify_human_needed(self, phone: str, last_message: str):
        text = (
            f"🤚 *ASSUMIR CONVERSA*\n"
            f"📱 `{phone}`\n"
            f"Última mensagem: _{last_message[:200]}_"
        )
        await self.send(text)

    async def notify_error(self, phone: str, error: str):
        text = f"❌ *ERRO no bot*\nNúmero: `{phone}`\n`{error[:300]}`"
        await self.send(text)
