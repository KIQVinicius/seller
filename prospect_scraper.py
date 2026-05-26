#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ImagenAI — Prospect Scraper (OpenStreetMap)
============================================
Captura leads B2B do OpenStreetMap via API Overpass (oficial, gratuita, ética)
e gera CSV pronto pra importar no board.

Uso:
    python prospect_scraper.py --cidade "São Paulo" --nicho hamburgueria --max 50
    python prospect_scraper.py --cidade "Curitiba" --nicho restaurante
    python prospect_scraper.py --cidade "Rio de Janeiro" --nicho pizzaria --max-pages 3

Output:
    prospect_imports/<lote>_YYYYMMDD.csv  →  phone,nome,negocio,lote

Por que OpenStreetMap?
- Dados públicos abertos (ODbL), uso comercial permitido
- API Overpass gratuita, sem chave de acesso
- Cobertura nacional crescente, dados de telefone, site, endereço
- Sem JavaScript/SPA — funciona com HTTP puro
- Sem risco de bloqueio/banimento (uso legítimo da API)
"""

import argparse
import asyncio
import csv
import logging
import re
import sqlite3
import sys
import unicodedata
import urllib.parse
from datetime import datetime
from pathlib import Path

import httpx

# ── Configuração ─────────────────────────────────────────────────────────────
BASE_DIR     = Path(__file__).parent.resolve()
DB_PATH      = BASE_DIR / "board" / "board.db"
OUTPUT_DIR   = BASE_DIR / "prospect_imports"
OUTPUT_DIR.mkdir(exist_ok=True)

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT   = "ImagenAI-Prospector/1.0 (contato@imagenai.com)"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("scraper")


# ── Mapeamento de nichos → tags OSM ─────────────────────────────────────────
# ── Blacklist de grandes redes (não são bons prospects pra ImagenAI) ────────
# Comparado case-insensitive como substring no nome.
BLACKLIST_REDES = {
    # Fast-food internacionais
    "mcdonald", "burger king", "bk delivery", "subway", "kfc", "habib", "habibs",
    "pizza hut", "domino", "starbucks", "popeyes", "wendy", "taco bell",
    "papa john", "outback", "applebees", "tgi friday", "hard rock",
    # Redes nacionais grandes
    "bob's", "bobs ", "giraffas", "madero", "spoleto", "china in box", "china box",
    "vivenda do camarão", "vivenda do camarao", "mister sheik", "mr. sheik",
    "casa do pão de queijo", "casa do pao de queijo", "coco bambu",
    "café do ponto", "cafe do ponto", "café suplicy", "cafe suplicy",
    "rei do mate", "kopenhagen", "cacau show", "brasil cacau",
    "ragazzo", "divino fogão", "divino fogao", "viena", "frango assado",
    "graal", "rei do pirão", "rei do pirao", "mr. mister", "patroni",
    # Padarias / lanchonetes grandes
    "tip top", "marispan", "panificadora bella paulista", "padaria bella",
    # Sorvetes/açaí
    "diletto", "bacio di latte", "ofner", "natural da terra",
    # Supermercados / atacado
    "carrefour", "extra", "pão de açúcar", "pao de acucar", "atacadão", "atacadao",
    "assaí", "assai", "walmart", "big bompreço", "bompreco", "dia ", "tenda atacado",
    # Postos / conveniência
    "ipiranga", "petrobras", "shell select", "ame ", "select ",
    # Farmácias grandes
    "drogasil", "droga raia", "pacheco", "pague menos", "panvel", "venancio",
    "drogaria são paulo", "drogaria sao paulo", "drogaria onofre",
    # Moda
    "renner", "riachuelo", "c&a", "marisa", "havaianas", "centauro",
    "decathlon", "lojas americanas", "magazine luiza",
    # Misc
    "bauducco", "outback", "fogo de chão", "fogo de chao", "barbacoa",
    "porcão", "porcao",
}


NICHO_TAGS = {
    "hamburgueria":  [('amenity=fast_food', 'cuisine~"burger|hamburger"'),
                      ('amenity=restaurant', 'cuisine~"burger|hamburger"')],
    "restaurante":   [('amenity=restaurant',)],
    "pizzaria":      [('amenity=restaurant', 'cuisine~"pizza"'),
                      ('amenity=fast_food', 'cuisine~"pizza"')],
    "lanchonete":    [('amenity=fast_food',), ('amenity=cafe',)],
    "padaria":       [('shop=bakery',), ('amenity=cafe', 'cuisine~"bakery"')],
    "cafeteria":     [('amenity=cafe',)],
    "salao":         [('shop=hairdresser',), ('shop=beauty',)],
    "barbearia":     [('shop=hairdresser', 'name~"barbearia|barber"i')],
    "loja_roupas":   [('shop=clothes',)],
    "calcados":      [('shop=shoes',)],
    "academia":      [('leisure=fitness_centre',), ('leisure=sports_centre',)],
    "pet_shop":      [('shop=pet',)],
    "farmacia":      [('amenity=pharmacy',)],
    "supermercado":  [('shop=supermarket',), ('shop=convenience',)],
    "otica":         [('shop=optician',)],
    "joalheria":     [('shop=jewelry',)],
}


# ── Utilidades ──────────────────────────────────────────────────────────────
def slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()


def clean_phone(raw: str) -> str:
    """Extrai dígitos e normaliza para formato Z-API (55XXXXXXXXXXX)."""
    if not raw:
        return ""
    # Remove tudo que não for dígito ou '+'
    raw = str(raw).split(";")[0].split(",")[0].strip()  # pega só o 1º se múltiplos
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    # 0800 é call center, descarta
    if digits.startswith("0800"):
        return ""
    # Remove '0' inicial de DDD (ex: 011 → 11)
    digits = digits.lstrip("0")
    # Adiciona código do Brasil se não tiver
    if len(digits) == 10 or len(digits) == 11:
        digits = "55" + digits
    if len(digits) < 12 or len(digits) > 13:
        return ""
    # Valida prefixo BR e DDD
    if not digits.startswith("55"):
        return ""
    ddd = digits[2:4]
    if int(ddd) < 11 or int(ddd) > 99:
        return ""
    return digits


def phone_is_valid(phone: str) -> bool:
    return bool(re.match(r"^55\d{10,11}$", phone))


def load_existing_phones() -> set:
    """Carrega telefones já cadastrados no board pra dedup."""
    if not DB_PATH.exists():
        log.warning(f"board.db não encontrado em {DB_PATH}. Sem dedup.")
        return set()
    try:
        conn = sqlite3.connect(str(DB_PATH))
        rows = []
        for tbl in ("prospects", "cards", "optout"):
            try:
                rows += conn.execute(f"SELECT phone FROM {tbl} WHERE phone IS NOT NULL").fetchall()
            except Exception:
                pass
        conn.close()
        return {r[0] for r in rows if r[0]}
    except Exception as e:
        log.warning(f"Erro lendo board.db: {e}")
        return set()


# ── Overpass query builder ──────────────────────────────────────────────────
def build_query(cidade: str, nicho: str, max_items: int = 200) -> str:
    """Monta query Overpass QL para buscar negócios numa cidade com telefone."""
    tag_specs = NICHO_TAGS.get(nicho.lower())
    if not tag_specs:
        raise ValueError(f"Nicho '{nicho}' não suportado. Use: {', '.join(NICHO_TAGS.keys())}")

    # Monta os filtros para cada combinação de tags
    filters = []
    for tag_set in tag_specs:
        # Cada tag_set é uma tupla: ('amenity=restaurant', 'cuisine~"pizza"')
        tag_str = ""
        for tag in tag_set:
            if "=" in tag and "~" not in tag:
                k, v = tag.split("=", 1)
                tag_str += f'["{k}"="{v}"]'
            elif "~" in tag:
                k, v = tag.split("~", 1)
                tag_str += f'["{k}"~{v}]'
            else:
                tag_str += f'[{tag}]'
        # Para cada filtro, queremos node OU way (o way representa polígonos)
        filters.append(f'  node{tag_str}["phone"](area.a);')
        filters.append(f'  way{tag_str}["phone"](area.a);')
        # Tenta também contact:phone (variante OSM)
        tag_str_ct = tag_str.replace('["phone"]', '')
        filters.append(f'  node{tag_str_ct}["contact:phone"](area.a);')

    filters_str = "\n".join(filters)
    return f"""[out:json][timeout:60];
area["name"="{cidade}"]["admin_level"~"8|9|10"]->.a;
(
{filters_str}
);
out center {max_items};
"""


# ── Pipeline principal ──────────────────────────────────────────────────────
async def fetch_overpass(query: str) -> dict:
    """Faz a requisição GET para Overpass API."""
    url = OVERPASS_URL + "?data=" + urllib.parse.quote(query)
    async with httpx.AsyncClient(timeout=90.0, headers={"User-Agent": USER_AGENT}) as client:
        log.info("Consultando OpenStreetMap...")
        r = await client.get(url)
        if r.status_code != 200:
            log.error(f"Overpass retornou {r.status_code}: {r.text[:200]}")
            return {"elements": []}
        return r.json()


def is_rede_grande(nome: str) -> bool:
    """Verifica se o nome bate com alguma rede grande na blacklist."""
    nome_low = nome.lower()
    return any(rede in nome_low for rede in BLACKLIST_REDES)


def parse_elements(data: dict, nicho: str, keep_chains: bool = False) -> list[dict]:
    """Extrai prospects válidos do retorno da Overpass."""
    results = []
    seen_phones = set()
    filtered_chains = 0

    for el in data.get("elements", []):
        tags = el.get("tags", {})
        nome = (tags.get("name") or "").strip()
        if not nome:
            continue

        # Filtra grandes redes (a menos que --keep-chains)
        if not keep_chains and is_rede_grande(nome):
            filtered_chains += 1
            log.debug(f"  [rede grande filtrada] {nome}")
            continue

        # Tenta phone, contact:phone, contact:mobile
        raw_phone = (tags.get("phone")
                     or tags.get("contact:phone")
                     or tags.get("contact:mobile")
                     or "")
        phone = clean_phone(raw_phone)
        if not phone_is_valid(phone):
            continue
        if phone in seen_phones:
            continue
        seen_phones.add(phone)

        # Monta tipo de negócio mais específico se possível
        cuisine = tags.get("cuisine", "")
        negocio = nicho.replace("_", " ").capitalize()
        if cuisine:
            negocio = f"{negocio} ({cuisine.replace(';', ', ')})"

        results.append({
            "phone":   phone,
            "nome":    nome[:60],   # trunca nomes muito longos
            "negocio": negocio[:60],
            "lote":    "",  # preenchido depois
            "_extra": {
                "website":  tags.get("website") or tags.get("contact:website") or "",
                "endereco": _format_address(tags),
                "cidade":   tags.get("addr:city", ""),
            }
        })

    if filtered_chains > 0:
        log.info(f"  ✂  {filtered_chains} grandes redes filtradas (use --keep-chains pra incluir)")

    return results


def _format_address(tags: dict) -> str:
    parts = []
    if tags.get("addr:street"):
        s = tags["addr:street"]
        if tags.get("addr:housenumber"):
            s += f", {tags['addr:housenumber']}"
        parts.append(s)
    if tags.get("addr:suburb"):
        parts.append(tags["addr:suburb"])
    if tags.get("addr:city"):
        parts.append(tags["addr:city"])
    return " - ".join(parts)


# ── API reutilizável ────────────────────────────────────────────────────────
async def scrape_prospects(
    cidade: str,
    nicho: str,
    max_results: int = 100,
    keep_chains: bool = False,
    dedup_against_db: bool = True,
) -> dict:
    """
    Busca prospects no OSM até obter `max_results` NOVOS (após dedup),
    fazendo over-fetch iterativo se preciso.

    Retorna:
      {
        "ok": bool,
        "count": int,                  # qtos novos retornados
        "results": [{...}, ...],
        "raw_count": int,              # total bruto encontrado no mapa
        "filtered_existing": int,      # qtos já estavam no board
        "exhausted": bool,             # True se a cidade não tinha mais novos
        "error": str | None,
      }
    """
    if nicho not in NICHO_TAGS:
        return {"ok": False, "error": f"Nicho '{nicho}' inválido",
                "count": 0, "results": [], "raw_count": 0,
                "filtered_existing": 0, "exhausted": False}

    try:
        existing = load_existing_phones() if dedup_against_db else set()

        # Over-fetch iterativo: começa com 5x, vai dobrando até 50x ou até completar.
        BUFFER_STEPS = [5, 15, 35, 60]
        HARD_CAP     = 1500   # nunca pede mais que isso

        all_raw          = []
        all_raw_phones   = set()
        new_results      = []
        last_raw_count   = 0
        exhausted        = False

        for step, mult in enumerate(BUFFER_STEPS):
            target_buffer = min(max_results * mult, HARD_CAP)
            log.info(f"  Round {step+1}: buscando até {target_buffer} no OSM…")
            query = build_query(cidade, nicho, target_buffer)
            data  = await fetch_overpass(query)
            raw   = parse_elements(data, nicho, keep_chains=keep_chains)

            # Acumula sem duplicar entre rounds
            for r in raw:
                if r["phone"] not in all_raw_phones:
                    all_raw_phones.add(r["phone"])
                    all_raw.append(r)

            # Dedup contra board
            new_results = [r for r in all_raw if r["phone"] not in existing]
            log.info(f"    bruto acumulado: {len(all_raw)} | já no board: {len(all_raw)-len(new_results)} | novos: {len(new_results)}")

            if len(new_results) >= max_results:
                break  # temos o suficiente

            # Se o número bruto não cresceu desde a última iteração, esgotou
            if step > 0 and len(all_raw) == last_raw_count:
                log.info(f"    OSM esgotado para {cidade}/{nicho} — sem mais resultados.")
                exhausted = True
                break

            # Se o OSM retornou menos que o pedido, esgotou
            if len(raw) < target_buffer * 0.7:
                log.info(f"    OSM retornou {len(raw)} < {int(target_buffer*0.7)} — esgotado.")
                exhausted = True
                break

            last_raw_count = len(all_raw)

        # Limita ao desejado
        filtered_existing = len(all_raw) - len(new_results)
        if len(new_results) > max_results:
            new_results = new_results[:max_results]

        # Achata _extra
        flat_results = []
        for r in new_results:
            flat_results.append({
                "phone":    r["phone"],
                "nome":     r["nome"],
                "negocio":  r["negocio"],
                "endereco": r["_extra"]["endereco"],
                "website":  r["_extra"]["website"],
            })

        return {
            "ok": True,
            "count": len(flat_results),
            "results": flat_results,
            "raw_count": len(all_raw),
            "filtered_existing": filtered_existing,
            "exhausted": exhausted and len(flat_results) < max_results,
            "error": None,
        }
    except Exception as e:
        log.exception("Erro no scrape_prospects")
        return {"ok": False, "error": str(e),
                "count": 0, "results": [], "raw_count": 0,
                "filtered_existing": 0, "exhausted": False}


# ── Runner CLI ──────────────────────────────────────────────────────────────
async def run(args):
    log.info(f"Cidade: {args.cidade} | Nicho: {args.nicho} | Limite: {args.max}")

    existing = load_existing_phones()
    log.info(f"Telefones já cadastrados (pra dedup): {len(existing)}")

    query = build_query(args.cidade, args.nicho, args.max * 3)  # busca 3x pra compensar duplicatas

    if args.verbose:
        log.info(f"\nQuery Overpass:\n{query}")

    try:
        data = await fetch_overpass(query)
    except Exception as e:
        log.error(f"Erro na consulta: {e}")
        return

    raw_results = parse_elements(data, args.nicho, keep_chains=args.keep_chains)
    log.info(f"Resultados após filtro de redes: {len(raw_results)}")

    # Dedup contra board
    new_results = [r for r in raw_results if r["phone"] not in existing]
    log.info(f"Após dedup com board.db: {len(new_results)}")

    # Limita ao max
    if len(new_results) > args.max:
        new_results = new_results[:args.max]

    # Aplica lote
    for r in new_results:
        r["lote"] = args.lote

    if not new_results:
        log.warning("\n⚠ Nenhum prospect novo encontrado.")
        log.warning("Sugestões:")
        log.warning("  • Cidade tem que estar EXATA como no OSM (use acentos certos)")
        log.warning("  • Tente uma cidade maior ou um nicho mais comum")
        log.warning("  • Use --verbose pra ver a query enviada à OSM")
        return

    # Salva CSV principal (formato do board)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    output_file = OUTPUT_DIR / f"{slug(args.lote)}_{timestamp}.csv"
    with open(output_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["phone", "nome", "negocio", "lote"])
        writer.writeheader()
        for r in new_results:
            writer.writerow({k: r[k] for k in ("phone", "nome", "negocio", "lote")})

    # Salva CSV detalhado (com endereço/site, pra revisão)
    detail_file = OUTPUT_DIR / f"{slug(args.lote)}_{timestamp}_DETALHADO.csv"
    with open(detail_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["phone", "nome", "negocio", "endereco", "website", "lote"])
        for r in new_results:
            writer.writerow([
                r["phone"], r["nome"], r["negocio"],
                r["_extra"]["endereco"], r["_extra"]["website"], r["lote"]
            ])

    log.info(f"\n✅ {len(new_results)} prospects novos capturados")
    log.info(f"📂 CSV principal (importar no board):")
    log.info(f"   {output_file}")
    log.info(f"📋 CSV detalhado (com endereço/site):")
    log.info(f"   {detail_file}")
    log.info(f"\n👉 Próximo passo:")
    log.info(f"   Dashboard → Prospecção → 📄 Importar CSV → escolha {output_file.name}")


def main():
    p = argparse.ArgumentParser(
        description="Scraper de prospects B2B via OpenStreetMap",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Nichos suportados:
  {', '.join(NICHO_TAGS.keys())}

Exemplos:
  python prospect_scraper.py --cidade "São Paulo" --nicho hamburgueria --max 50
  python prospect_scraper.py --cidade "Curitiba" --nicho restaurante --lote "Curitiba_Rest_Mai"
  python prospect_scraper.py --cidade "Rio de Janeiro" --nicho pizzaria --max 30
""")
    p.add_argument("--cidade", required=True, help="Cidade alvo (ex: 'São Paulo')")
    p.add_argument("--nicho", required=True, choices=list(NICHO_TAGS.keys()),
                   help=f"Tipo de negócio")
    p.add_argument("--lote", default=None,
                   help="Nome do lote (padrão: <nicho>_<cidade>)")
    p.add_argument("--max", type=int, default=100, help="Máximo de prospects (default: 100)")
    p.add_argument("--keep-chains", action="store_true", dest="keep_chains",
                   help="Mantém grandes redes (McDonald's, Habib's, etc) — filtradas por padrão")
    p.add_argument("--verbose", action="store_true", help="Mostra a query Overpass enviada")
    args = p.parse_args()

    if not args.lote:
        args.lote = f"{args.nicho}_{slug(args.cidade)}"

    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        log.warning("\nInterrompido pelo usuário.")
        sys.exit(130)


if __name__ == "__main__":
    main()
