from listing_review.signals import compute_signals, haversine_km

BASE = dict(title="Apartamento en venta", description="", price_per_m2=2_000_000, area_m2=100,
            latitude=4.81, longitude=-75.69, terrace_heavy_flag=False, area_mismatch_flag=False)


def sig(**over):
    l = {**BASE, **over}
    return compute_signals(l, city_median_ppm2=5_000_000, barrio_center=(4.81, -75.69),
                           shared_coordinate_count=1, duplicate_candidates=0)


def test_extreme_low_price():
    assert sig()["extreme_low_price"] is True          # 0.4 of median
    assert sig(price_per_m2=4_000_000)["extreme_low_price"] is False


def test_terrace_area_from_text():
    s = sig(description="Área construida 85 m2 más terraza de 60 m2")
    assert s["mentions_terrace"] and s["terrace_area_in_text_m2"] == 60.0


def test_terrace_share():
    assert sig(area_terrace_m2=40)["terrace_large_share"] is True
    assert sig(area_terrace_m2=10)["terrace_large_share"] is False


def test_rental_and_project_keywords():
    s = sig(title="Se arrienda apartamento", description="Precios desde 250 millones, preventa")
    assert s["mentions_rental"] and s["mentions_from_price"] and s["mentions_project"]


def test_location_far_and_placeholder():
    s = compute_signals({**BASE, "latitude": 4.95}, city_median_ppm2=None, barrio_center=(4.81, -75.69),
                        shared_coordinate_count=40, duplicate_candidates=2)
    assert s["location_far_from_barrio"] and s["placeholder_coordinates"] and s["possible_duplicate"]
    assert "extreme_low_price" not in s


def test_haversine_sanity():
    assert 15 < haversine_km(4.81, -75.69, 4.95, -75.69) < 16


def test_terrace_regex_does_not_cross_lines_or_commas():
    s = sig(title="Apto con terraza", description="Área construida 85 m2, terraza de 60 m2.")
    assert s["terrace_area_in_text_m2"] == 60.0
    s = sig(title="Apto con terraza, área 85 m2", description="")
    assert "terrace_area_in_text_m2" not in s
