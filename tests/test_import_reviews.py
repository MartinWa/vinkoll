"""Unit tests for the pure helpers in tools/import_reviews.py (no network)."""

import pytest

from tools.import_reviews import instant_second, is_wine, review_key, wine_type


@pytest.mark.parametrize(
    "category",
    [
        "Vitt vin, Friskt & Fruktigt",
        "Rött vin",
        "Rött vin, Kryddigt & Mustigt",
        "Mousserande vin, Vitt Torrt",
        "Late bottled vintage port",
        "port",
        "VITT VIN",
    ],
)
def test_wine_categories_are_included(category):
    assert is_wine(category)


@pytest.mark.parametrize(
    "category",
    [
        "Öl, Ale",
        "Öl, Ljus lager, Pilsner - tysk stil",
        "Öl, Torr porter och stout",  # "porter" must not match the port word boundary
        "Ljus rom",
        "Mörk rom & Lagrad sockerrörssprit",
        "Cognac VSOP",
        "Cider, Torr och halvtorr",
        "Blanddryck, Söt",
        "",
        None,
    ],
)
def test_non_wine_categories_are_excluded(category):
    assert not is_wine(category)


@pytest.mark.parametrize(
    ("category", "expected"),
    [
        ("Mousserande vin, Vitt Torrt", "sparkling"),  # mousserande wins over vitt
        ("Vitt vin, Druvigt & Blommigt", "white"),
        ("Rosévin", "rose"),
        ("Rose wine", "rose"),
        ("Rött vin, Fruktigt & Smakrikt", "red"),
        ("Late bottled vintage port", "other"),
        ("Öl, Ale", "other"),
        (None, "other"),
    ],
)
def test_wine_type_mapping(category, expected):
    assert wine_type(category) == expected


def test_review_key_derivation_is_fixed():
    # Hard-coded vectors: the scheme must never drift, or re-runs would duplicate
    # reviews instead of replaying them.
    expected_first = "54a4cdcf-14ef-5506-a64f-f6600b313514"
    expected_second = "3142a2f8-c624-5985-8527-1d41abf62faa"
    assert review_key("1234567", "2024-01-15") == expected_first
    assert review_key("7654321", "2023-12-24") == expected_second


def test_review_key_is_deterministic_and_input_sensitive():
    assert review_key("1234567", "2024-01-15") == review_key("1234567", "2024-01-15")
    assert review_key("1234567", "2024-01-15") != review_key("1234567", "2024-01-16")
    assert review_key("1234567", "2024-01-15") != review_key("7654321", "2024-01-15")


def test_instant_second_prefix():
    assert instant_second("2026-01-15T10:30:00Z") == "2026-01-15T10:30:00"
    assert instant_second("2026-01-15T10:30:00.123456+00:00") == "2026-01-15T10:30:00"
    assert instant_second(None) == ""
    assert instant_second("") == ""
