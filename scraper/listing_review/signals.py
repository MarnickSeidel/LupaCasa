"""
Deterministic checks run before the LLM sees a listing.

Anything code can compute exactly (ratios, distances, keyword hits) is computed
here and handed to the model as facts, so the model spends its judgment on what
code can't do: reading the description and noticing it contradicts the numbers.
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional

from .schema import normalize

EXTREME_LOW_RATIO = 0.45      # price/m2 below 45% of the city median for the type
LOCATION_FAR_KM = 3.0         # listing > 3 km from its barrio's typical location
PLACEHOLDER_MIN_SHARED = 15   # this many listings on the exact same point
TERRACE_SHARE = 0.30          # terrace >= 30% of the scored area

_TEXT_PATTERNS = {
    "mentions_rental": r"\b(arriendo|arrienda|se arrienda|alquiler|canon de arrendamiento)\b",
    "mentions_from_price": r"\b(desde|precios? desde|a partir de)\b",
    "mentions_project": r"\b(preventa|sobre planos|proyecto|entrega en)\b",
    "mentions_exchange": r"\b(permuta|permuto|recibo (carro|vehiculo|apartamento|casa))\b",
    "mentions_terrace": r"\b(terraza|balcon|patio|azotea)\b",
    "mentions_lot": r"\b(lote|terreno)\b",
    "mentions_sold": r"\b(vendido|ya se vendio|negociado)\b",
}
_TERRACE_AREA = re.compile(r"(terraza|balcon|patio)[^.\d\n,;]{0,15}(\d{1,4}(?:[.,]\d+)?)\s*m", re.I)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def listing_text(listing: dict[str, Any]) -> str:
    """All seller-written text, used for keyword checks and evidence matching."""
    parts = [listing.get("title"), listing.get("description"), listing.get("address")]
    for row in listing.get("technical_sheet") or []:
        if isinstance(row, dict):
            parts.append(f"{row.get('label') or row.get('field')}: {row.get('value')}")
    return "\n".join(str(p) for p in parts if p)


def compute_signals(
    listing: dict[str, Any],
    *,
    city_median_ppm2: Optional[float],
    barrio_center: Optional[tuple[float, float]],
    shared_coordinate_count: int,
    duplicate_candidates: int,
) -> dict[str, Any]:
    s: dict[str, Any] = {}
    ppm2 = listing.get("price_per_m2")
    if ppm2 and city_median_ppm2:
        ratio = float(ppm2) / float(city_median_ppm2)
        s["ppm2_vs_city_median"] = round(ratio, 2)
        s["extreme_low_price"] = ratio < EXTREME_LOW_RATIO

    s["terrace_heavy_flag"] = bool(listing.get("terrace_heavy_flag"))
    s["area_mismatch_flag"] = bool(listing.get("area_mismatch_flag"))
    area = listing.get("area_m2") or 0
    terrace = listing.get("area_terrace_m2") or 0
    s["terrace_large_share"] = bool(area and terrace and terrace / area >= TERRACE_SHARE)

    text = normalize(listing_text(listing))
    for name, pattern in _TEXT_PATTERNS.items():
        s[name] = re.search(pattern, text) is not None
    m = _TERRACE_AREA.search(text)
    if m:
        s["terrace_area_in_text_m2"] = float(m.group(2).replace(",", "."))

    lat, lon = listing.get("latitude"), listing.get("longitude")
    if lat is not None and lon is not None and barrio_center:
        km = haversine_km(float(lat), float(lon), barrio_center[0], barrio_center[1])
        s["km_from_barrio_center"] = round(km, 2)
        s["location_far_from_barrio"] = km > LOCATION_FAR_KM
    s["placeholder_coordinates"] = shared_coordinate_count >= PLACEHOLDER_MIN_SHARED
    s["possible_duplicate"] = duplicate_candidates > 0
    return s
