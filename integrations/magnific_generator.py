import asyncio
import logging
import os
from typing import Literal

import httpx

logger = logging.getLogger(__name__)

MAGNIFIC_API_KEY = os.getenv("MAGNIFIC_API_KEY", "")
MAGNIFIC_BASE    = os.getenv("MAGNIFIC_BASE_URL", "https://api.magnific.com/v1")

# Modelo padrão — ajustável via .env
# Opções: flux_pro (Flux 2 Pro), seadragon (Seadragon 5.0 Lite), nano_banana (Nano Banana 2), kling (Kling 2.5)
DEFAULT_MODEL = os.getenv("MAGNIFIC_MODEL", "flux_pro")

# Mapeamento de nomes pro Magnific API
MODEL_MAP = {
    "flux_pro": "flux_pro",
    "flux": "flux_pro",
    "seadragon": "seadragon_5_lite",
    "seadragon_5": "seadragon_5_lite",
    "nano_banana": "nano_banana_2",
    "nano": "nano_banana_2",
    "kling": "kling_2_5",
    "kling_2": "kling_2_5",
}

POLL_INTERVAL = 5   # segundos entre verificações
POLL_TIMEOUT  = 300  # máximo de espera (5 min)


class MagnificGeneratorError(Exception):
    pass


class MagnificGenerator:
    def __init__(self):
        self.api_key = MAGNIFIC_API_KEY

    def _headers(self) -> dict:
        return {
            "x-magnific-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    async def generate(
        self,
        prompt: str,
        negative_prompt: str = "",
        model: str = DEFAULT_MODEL,
        width: int = 1024,
        height: int = 1024,
        num_images: int = 1,
        webhook_url: str = "",
    ) -> list[str]:
        """
        Gera imagens usando o Magnific (Flux, Seadragon, etc.).
        Retorna lista de URLs das imagens geradas.
        """
        if not self.api_key:
            raise MagnificGeneratorError("MAGNIFIC_API_KEY não configurada no .env")

        # Normalizar nome do modelo
        model = model.lower()
        if model not in MODEL_MAP:
            raise MagnificGeneratorError(
                f"Modelo inválido: {model}. Use: {', '.join(MODEL_MAP.keys())}"
            )
        api_model = MODEL_MAP[model]

        task_id = await self._submit(
            prompt,
            negative_prompt,
            api_model,
            width,
            height,
            num_images,
            webhook_url,
        )
        logger.info("Magnific generation %s submetida com modelo %s", task_id, api_model)

        result_urls = await self._poll(task_id)
        logger.info("Magnific generation %s concluída: %d imagens", task_id, len(result_urls))
        return result_urls

    async def _submit(
        self,
        prompt: str,
        negative_prompt: str,
        model: str,
        width: int,
        height: int,
        num_images: int,
        webhook_url: str,
    ) -> str:
        payload = {
            "prompt": prompt,
            "model": model,
            "width": width,
            "height": height,
            "num_images": num_images,
        }
        if negative_prompt:
            payload["negative_prompt"] = negative_prompt
        if webhook_url:
            payload["webhook_url"] = webhook_url

        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{MAGNIFIC_BASE}/ai/mystic",
                json=payload,
                headers=self._headers(),
            )
            if resp.status_code not in (200, 201, 202):
                raise MagnificGeneratorError(
                    f"Magnific submit falhou [{resp.status_code}]: {resp.text[:300]}"
                )
            try:
                data = resp.json()
                task_id = data.get("data", {}).get("task_id")
                if not task_id:
                    raise MagnificGeneratorError(f"Magnific não retornou task_id: {data}")
                return str(task_id)
            except Exception as e:
                raise MagnificGeneratorError(f"Magnific response inválido: {str(e)}")

    async def _poll(self, task_id: str) -> list[str]:
        """
        Poll para status da geração e retorna lista de URLs.
        Status esperados: CREATED, IN_PROGRESS, COMPLETED, FAILED
        """
        elapsed = 0
        async with httpx.AsyncClient(timeout=15) as client:
            while elapsed < POLL_TIMEOUT:
                await asyncio.sleep(POLL_INTERVAL)
                elapsed += POLL_INTERVAL

                resp = await client.get(
                    f"{MAGNIFIC_BASE}/ai/mystic/{task_id}",
                    headers=self._headers(),
                )
                if resp.status_code != 200:
                    logger.warning("Magnific poll [%s] status %s", task_id, resp.status_code)
                    continue

                try:
                    full_data = resp.json()
                    data = full_data.get("data", {})
                    status = (data.get("status") or "").upper()

                    if status == "COMPLETED":
                        # results em data.generated é um array de URLs
                        generated = data.get("generated", [])
                        if not generated:
                            raise MagnificGeneratorError(
                                f"Magnific COMPLETED mas sem generated URLs: {data}"
                            )
                        return generated

                    if status == "FAILED":
                        error_msg = data.get("error", {}).get("message", "Unknown error")
                        raise MagnificGeneratorError(f"Magnific generation falhou: {error_msg}")

                    logger.debug("Magnific task %s — status %s (%ds)", task_id, status, elapsed)
                except Exception as e:
                    if isinstance(e, MagnificGeneratorError):
                        raise
                    logger.error("Magnific poll response parsing error: %s", e)
                    continue

        raise MagnificGeneratorError(f"Magnific timeout após {POLL_TIMEOUT}s para task {task_id}")
