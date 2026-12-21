"""End-to-end against a real (throwaway!) Postgres with the migrations applied.

Skipped unless TEST_DATABASE_URL is set. Never point it at production: the test
inserts and deletes rows in the fake city 'Testville'.
"""
import os
import uuid

import pytest
from fakes import FakeClient, StaticBackend, tool_use

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL")

CITY = "Testville"


@pytest.fixture()
def conn():
    import psycopg2

    c = psycopg2.connect(os.environ["TEST_DATABASE_URL"])
    _cleanup(c)
    _seed(c)
    yield c
    _cleanup(c)
    c.close()


def _cleanup(c):
    with c.cursor() as cur:
        cur.execute("DELETE FROM listings WHERE city = %s", (CITY,))
    c.commit()


def _seed(c):
    rows = []
    for i in range(12):
        area = 80 + i
        price = int(area * (4_000_000 + i * 50_000))
        rows.append((f"rv-test-{i}", f"Apartamento {i}", price, area, area, price / area, 50 - i,
                     "Apartamento en venta en Cerritos."))
    # The top-scored listing has the terrace counted as built area.
    rows[0] = ("rv-test-0", "Apto con terraza", 300_000_000, 145, 145, 300_000_000 / 145, 99,
               "Área construida 85 m2, terraza de 60 m2.")
    with c.cursor() as cur:
        for ext, title, price, area, built, ppm2, score, desc in rows:
            cur.execute(
                """
                INSERT INTO listings (id, external_id, title, price_cop, area_m2, area_built_m2,
                  price_per_m2, price_per_m2_built, deal_score, is_deal, is_active, city,
                  neighborhood, property_type, operation_type, url, description, date_scraped,
                  first_seen_at, last_seen_at, last_changed_at, times_seen, estrato)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true,true,%s,'Cerritos','apartamento','venta',
                        'https://example.test','' || %s, now(), now(), now(), now(), 1, 4)
                """,
                (str(uuid.uuid4()), ext, title, price, area, built, ppm2, ppm2, score, CITY, desc),
            )
    c.commit()


def test_review_then_approve_correction_and_exclusion(conn):
    import apply_reviews
    from listing_review import data
    from listing_review.agent import review_listing
    from review_top_listings import signals_for

    from db import refresh_deals_after_scrape

    top = data.select_candidates(conn, per_city=10, city=CITY)
    assert len(top) == 10
    first = data.load_listing(conn, top[0]["id"])
    assert first["external_id"] == "rv-test-0"

    sig, median = signals_for(conn, first, {})
    assert sig["mentions_terrace"] and sig["terrace_area_in_text_m2"] == 60.0

    fix = {"verdict": "exclude", "reason": "area_includes_terrace",
           "evidence": "Área construida 85 m2, terraza de 60 m2", "evidence_source": "listing_text",
           "explanation": "Built area includes a 60 m2 terrace.", "suggested_changes": {"area_built_m2": 85}}
    run = review_listing(FakeClient([tool_use("submit_review", fix)]), first, sig, StaticBackend(),
                         city_median_ppm2=median)
    rid = data.save_review(conn, first, run.result, signals=sig, model="fake", run_id="t", usage=run.usage)

    # Reviewed in its current version -> not selected again.
    assert "rv-test-0" not in {data.load_listing(conn, r["id"])["external_id"]
                               for r in data.select_candidates(conn, per_city=10, city=CITY)}

    apply_reviews.cmd_decide(conn, [rid[:8]], approve=True, by="test", refresh=False)
    fixed = data.load_listing(conn, first["id"])
    assert fixed["area_built_m2"] == 85 and fixed["area_m2"] == 85
    assert round(fixed["price_per_m2"]) == round(300_000_000 / 85)

    # A second listing gets excluded.
    second = data.load_listing(conn, top[1]["id"])
    bad = {"verdict": "exclude", "reason": "not_for_sale", "evidence": "Apartamento en venta en Cerritos",
           "evidence_source": "listing_text", "explanation": "test"}
    run2 = review_listing(FakeClient([tool_use("submit_review", bad)]), second, {}, StaticBackend())
    rid2 = data.save_review(conn, second, run2.result, signals={}, model="fake", run_id="t", usage=run2.usage)
    apply_reviews.cmd_decide(conn, [rid2[:8]], approve=True, by="test", refresh=False)

    refresh_deals_after_scrape(conn, city=CITY)
    excluded = data.load_listing(conn, second["id"])
    assert excluded["deal_score"] is None and excluded["is_deal"] is False
    with conn.cursor() as cur:
        cur.execute("SELECT status, decided_by FROM listing_reviews WHERE id = %s", (rid2,))
        assert cur.fetchone() == ("approved", "test")
