from __future__ import annotations

import csv
from pathlib import Path

import pytest

from keeya_skills.ingestion.bank_statement_brand_profiles import BRAND_PROFILES, detect_brand

FIXTURES_DIR = Path(__file__).with_name("fixtures") / "fr_banks"


def _load_fixture(name: str) -> tuple[list[str], list[dict[str, str]]]:
    fixture_text = (FIXTURES_DIR / name).read_text(encoding="utf-8")
    reader = csv.DictReader(fixture_text.splitlines(), delimiter=";")
    return list(reader.fieldnames or []), [dict(row) for row in reader]


@pytest.mark.parametrize(
    ("brand_id", "fixture_name"),
    [
        ("bnp_paribas", "bnp_paribas.csv"),
        ("societe_generale", "societe_generale.csv"),
        ("credit_agricole", "credit_agricole.csv"),
        ("lcl", "lcl.csv"),
        ("banque_populaire", "banque_populaire.csv"),
    ],
)
def test_detect_brand_matches_each_supported_french_bank(
    brand_id: str,
    fixture_name: str,
) -> None:
    headers, rows = _load_fixture(fixture_name)

    profile = detect_brand(headers, rows)

    assert profile is not None
    assert profile.brand_id == brand_id


def test_registry_contains_only_expected_static_profiles() -> None:
    assert {profile.brand_id for profile in BRAND_PROFILES} == {
        "bnp_paribas",
        "societe_generale",
        "credit_agricole",
        "lcl",
        "banque_populaire",
    }


def test_detect_brand_does_not_guess_from_misaligned_header_and_banner() -> None:
    headers = [
        "Banque",
        "Date comptable BP",
        "Date valeur BP",
        "Operation BP",
        "Montant operation",
        "Solde compte",
        "Reference BP",
    ]
    rows = [
        {
            "Banque": "Societe Generale",
            "Date comptable BP": "01/03/2026",
            "Date valeur BP": "01/03/2026",
            "Operation BP": "ANONYME",
            "Montant operation": "0,00",
            "Solde compte": "0,00",
            "Reference BP": "ANON-001",
        }
    ]

    assert detect_brand(headers, rows) is None


def test_detect_brand_returns_none_for_unknown_export_shape() -> None:
    headers = ["Jour", "Details", "Valeur", "Solde final"]
    rows = [
        {
            "Jour": "01/03/2026",
            "Details": "ANONYME",
            "Valeur": "0,00",
            "Solde final": "0,00",
        }
    ]

    assert detect_brand(headers, rows) is None
