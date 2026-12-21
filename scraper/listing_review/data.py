"""
Database access for the listing review agent.

Every query is fixed and parameterised. The agent's tools call these functions;
the model never writes SQL and never sees credentials. Seller names and contact
details are not loaded, so they are never sent to the model.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from psycopg2.extras import Json, RealDictCursor

LISTING_COLUMNS = """
  id::text, external_id, title, description, address, technical_sheet,
  price_cop, area_m2, area_built_m2, area_private_m2, area_terrain_m2, area_terrace_m2,
  price_per_m2, price_per_m2_built, price_per_m2_private,
  property_type, operation_type, construction_state, city, neighborhood, conjunto,
  estrato, bedrooms, bathrooms, garage, latitude, longitude,
  deal_score, is_deal, terrace_heavy_flag, area_mismatch_flag, is_project,
  seller_type, url, source_fingerprint, first_seen_at
"""


def _rows(conn, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]


def select_candidates(
    conn, *, per_city: int, city: Optional[str] = None, force: bool = False
) -> list[dict[str, Any]]:
    """Top `per_city` listings by deal score per city, minus ones already reviewed
    in their current version (same source_fingerprint) unless force=True."""
    city_sql = "AND l.city ILIKE %s" if city else ""
    params: list[Any] = [city] if city else []
    params.append(per_city)
    skip_sql = "" if force else """
      AND NOT EXISTS (
        SELECT 1 FROM listing_reviews r
        WHERE r.listing_id = l.id
          AND r.source_fingerprint IS NOT DISTINCT FROM l.source_fingerprint
      )"""
    return _rows(
        conn,
        f"""
        WITH ranked AS (
          SELECT l.id, l.city, l.deal_score,
                 row_number() OVER (PARTITION BY l.city ORDER BY l.deal_score DESC, l.id) AS rank
          FROM listings l
          WHERE l.is_active
            AND NOT l.excluded_from_deals
            AND l.deal_score IS NOT NULL
            AND l.operation_type ILIKE '%%venta%%'
            {city_sql}
        )
        SELECT r.id::text AS id, r.city, r.rank
        FROM ranked r JOIN listings l ON l.id = r.id
        WHERE r.rank <= %s {skip_sql}
        ORDER BY r.city, r.rank
        """,
        params,
    )


def load_listing(conn, listing_id: str) -> dict[str, Any]:
    rows = _rows(conn, f"SELECT {LISTING_COLUMNS} FROM listings WHERE id = %s::uuid", (listing_id,))
    if not rows:
        raise KeyError(listing_id)
    row = rows[0]
    for k, v in list(row.items()):
        if hasattr(v, "isoformat"):
            row[k] = v.isoformat()
    return row


def city_median_ppm2(conn, city: str, property_type: Optional[str]) -> Optional[float]:
    rows = _rows(
        conn,
        """
        SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY price_per_m2) AS m, count(*) AS n
        FROM listings
        WHERE city = %s AND is_active AND NOT excluded_from_deals
          AND price_per_m2 IS NOT NULL AND area_m2 >= 5
          AND property_type IS NOT DISTINCT FROM %s
        """,
        (city, property_type),
    )
    r = rows[0]
    return float(r["m"]) if r["m"] is not None and r["n"] >= 10 else None


def barrio_center(conn, city: str, neighborhood: Optional[str]) -> Optional[tuple[float, float]]:
    if not neighborhood:
        return None
    rows = _rows(
        conn,
        """
        SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY latitude) AS lat,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY longitude) AS lon,
               count(*) AS n
        FROM listings
        WHERE city = %s AND neighborhood = %s AND is_active
          AND latitude IS NOT NULL AND longitude IS NOT NULL
        """,
        (city, neighborhood),
    )
    r = rows[0]
    return (float(r["lat"]), float(r["lon"])) if r["n"] >= 5 else None


def shared_coordinate_count(conn, city: str, lat, lon) -> int:
    if lat is None or lon is None:
        return 0
    rows = _rows(
        conn,
        "SELECT count(*) AS n FROM listings WHERE city = %s AND latitude = %s AND longitude = %s",
        (city, lat, lon),
    )
    return int(rows[0]["n"])


def comparables(conn, listing: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
    area = listing.get("area_m2") or 0
    if not area:
        return []
    return _rows(
        conn,
        """
        SELECT external_id, title, neighborhood, estrato, price_cop, area_m2,
               area_built_m2, area_terrace_m2, round(price_per_m2::numeric) AS price_per_m2,
               bedrooms, bathrooms
        FROM listings
        WHERE city = %s AND property_type IS NOT DISTINCT FROM %s
          AND id <> %s::uuid AND is_active AND NOT excluded_from_deals
          AND price_per_m2 IS NOT NULL
          AND area_m2 BETWEEN %s AND %s
        ORDER BY (neighborhood IS NOT DISTINCT FROM %s) DESC, abs(area_m2 - %s)
        LIMIT %s
        """,
        (
            listing["city"], listing.get("property_type"), listing["id"],
            area * 0.7, area * 1.3, listing.get("neighborhood"), area, limit,
        ),
    )


def price_history(conn, listing_id: str) -> list[dict[str, Any]]:
    rows = _rows(
        conn,
        """
        SELECT price_cop, recorded_at FROM listing_price_events
        WHERE listing_id = %s::uuid ORDER BY recorded_at DESC LIMIT 12
        """,
        (listing_id,),
    )
    for r in rows:
        r["recorded_at"] = r["recorded_at"].isoformat()
    return rows


def possible_duplicates(conn, listing: dict[str, Any], limit: int = 5) -> list[dict[str, Any]]:
    """Same city and type, area within 5%, price within 15%, and either within
    ~300 m or in the same conjunto."""
    area, price = listing.get("area_m2") or 0, listing.get("price_cop") or 0
    lat, lon = listing.get("latitude"), listing.get("longitude")
    if not area or not price:
        return []
    near_sql = "FALSE"
    params: list[Any] = [
        listing["city"], listing.get("property_type"), listing["id"],
        area * 0.95, area * 1.05, price * 0.85, price * 1.15,
    ]
    if lat is not None and lon is not None:
        near_sql = "(latitude BETWEEN %s AND %s AND longitude BETWEEN %s AND %s)"
        params += [lat - 0.003, lat + 0.003, lon - 0.003, lon + 0.003]
    params += [listing.get("conjunto"), limit]
    return _rows(
        conn,
        f"""
        SELECT external_id, title, price_cop, area_m2, neighborhood, conjunto, seller_type, url
        FROM listings
        WHERE city = %s AND property_type IS NOT DISTINCT FROM %s AND id <> %s::uuid
          AND is_active
          AND area_m2 BETWEEN %s AND %s AND price_cop BETWEEN %s AND %s
          AND ({near_sql} OR (conjunto IS NOT NULL AND conjunto = %s))
        LIMIT %s
        """,
        params,
    )


def save_review(
    conn,
    listing: dict[str, Any],
    result,
    *,
    signals: dict[str, Any],
    model: str,
    run_id: Optional[str],
    usage: dict[str, int],
) -> str:
    status = "pending" if result.needs_human else "no_action"
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE listing_reviews SET status = 'superseded'
            WHERE listing_id = %s::uuid AND status = 'pending'
            """,
            (listing["id"],),
        )
        cur.execute(
            """
            INSERT INTO listing_reviews (
              listing_id, external_id, city, run_id, model, verdict, reason, evidence,
              explanation, suggested_changes, signals, input_snapshot, source_fingerprint,
              deal_score_at_review, status, input_tokens, output_tokens
            ) VALUES (%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id::text
            """,
            (
                listing["id"], listing["external_id"], listing["city"], run_id, model,
                result.verdict, result.reason, result.evidence or None,
                _explanation(result), Json(result.suggested_changes or None),
                Json(signals), Json(snapshot(listing)), listing.get("source_fingerprint"),
                listing.get("deal_score"), status,
                usage.get("input_tokens"), usage.get("output_tokens"),
            ),
        )
        review_id = cur.fetchone()[0]
    conn.commit()
    return review_id


def snapshot(listing: dict[str, Any]) -> dict[str, Any]:
    """The listing fields the agent saw, minus ids and links."""
    return {k: v for k, v in listing.items() if k not in ("source_fingerprint",) and v not in (None, "", [])}


def _explanation(result) -> str:
    if not result.validation_notes:
        return result.explanation
    return f"{result.explanation} [validation: {'; '.join(result.validation_notes)}]"


def to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)
