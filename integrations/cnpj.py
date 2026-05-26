import re
import logging
import httpx
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

BRASILAPI_URL = "https://brasilapi.com.br/api/cnpj/v1/{cnpj}"

PORTE_MAP = {
    "MEI": "MEI",
    "ME": "Microempresa",
    "EPP": "Pequeno porte",
    "DEMAIS": "Médio/Grande porte",
}

_CNPJ_RE = re.compile(r"\d{2}\.?\d{3}\.?\d{3}\/?\d{4}-?\d{2}")


@dataclass
class CNPJData:
    cnpj: str
    razao_social: str
    nome_fantasia: str
    porte: str
    setor: str          # descrição do CNAE principal
    municipio: str
    uf: str
    capital_social: float
    data_abertura: str
    situacao: str       # ATIVA, BAIXADA, etc.

    def to_dict(self) -> dict:
        return {
            "cnpj": self.cnpj,
            "razao_social": self.razao_social,
            "nome_fantasia": self.nome_fantasia,
            "porte": self.porte,
            "setor_cnae": self.setor,
            "municipio": f"{self.municipio}/{self.uf}",
            "capital_social": self.capital_social,
            "data_abertura": self.data_abertura,
            "situacao": self.situacao,
        }

    def resumo_para_agente(self) -> str:
        """Texto compacto para injetar no contexto dos agentes."""
        nome = self.nome_fantasia or self.razao_social
        return (
            f"[CNPJ Verificado] Empresa: {nome} | "
            f"Porte: {self.porte} | "
            f"Setor: {self.setor} | "
            f"Localização: {self.municipio}/{self.uf} | "
            f"Capital social: R$ {self.capital_social:,.0f} | "
            f"Situação: {self.situacao}"
        )


def extract_cnpj(text: str) -> Optional[str]:
    """Extract and clean CNPJ from free text. Returns digits only or None."""
    match = _CNPJ_RE.search(text)
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group())
    if len(digits) != 14:
        return None
    return digits


def _validate_cnpj(cnpj: str) -> bool:
    """Basic CNPJ checksum validation."""
    if len(cnpj) != 14 or len(set(cnpj)) == 1:
        return False
    def calc(cnpj, n):
        weights = list(range(n, 1, -1))
        total = sum(int(d) * w for d, w in zip(cnpj, weights))
        rest = total % 11
        return 0 if rest < 2 else 11 - rest
    return calc(cnpj, 5) == int(cnpj[12]) and calc(cnpj, 6) == int(cnpj[13])


async def lookup_cnpj(cnpj_digits: str) -> Optional[CNPJData]:
    """Fetch company data from BrasilAPI. Returns None on error."""
    if not _validate_cnpj(cnpj_digits):
        logger.warning("Invalid CNPJ checksum: %s", cnpj_digits)
        return None

    url = BRASILAPI_URL.format(cnpj=cnpj_digits)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(url)
            if resp.status_code == 404:
                logger.info("CNPJ not found: %s", cnpj_digits)
                return None
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        logger.error("BrasilAPI error for %s: %s", cnpj_digits, exc)
        return None

    porte_raw = (data.get("porte") or "DEMAIS").upper()
    porte = PORTE_MAP.get(porte_raw, porte_raw)

    return CNPJData(
        cnpj=cnpj_digits,
        razao_social=data.get("razao_social", ""),
        nome_fantasia=data.get("nome_fantasia") or data.get("razao_social", ""),
        porte=porte,
        setor=data.get("cnae_fiscal_descricao", "Não informado"),
        municipio=data.get("municipio", ""),
        uf=data.get("uf", ""),
        capital_social=float(data.get("capital_social") or 0),
        data_abertura=data.get("data_inicio_atividade", ""),
        situacao=data.get("descricao_situacao_cadastral", ""),
    )
