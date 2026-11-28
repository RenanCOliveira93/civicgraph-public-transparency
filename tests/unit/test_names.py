from __future__ import annotations

import pytest

from civicgraph.normalization.names import company_name_key, display_quality, fold, name_similarity, person_name_key


def test_fold_and_person_key() -> None:
    assert fold("  José  Carlos d'Ávila ") == "JOSE CARLOS D AVILA"
    assert person_name_key("Maria da Conceição dos Santos") == "MARIA CONCEICAO SANTOS"


@pytest.mark.parametrize(
    "variant",
    [
        "Construtora Horizonte Ltda",
        "Construtora Horizonte Ltda.",
        "CONSTRUTORA HORIZONTE LTDA",
        "CONSTRUTORA HORIZONTE LIMITADA",
    ],
)
def test_company_suffixes(variant: str) -> None:
    assert company_name_key(variant) == "CONSTRUTORA HORIZONTE"


def test_similarity_is_order_insensitive_and_catches_typos() -> None:
    assert name_similarity("PEREIRA JOSE CARLOS", "JOSE CARLOS PEREIRA") == 1.0
    assert name_similarity("PATRICIA NUNES ARANTE", "PATRICIA NUNES ARANTES") > 0.95
    assert name_similarity("RICARDO MENEZES LOBO", "ANA BEATRIZ COUTINHO") < 0.5


def test_display_preference() -> None:
    assert display_quality("Patrícia Nunes") > display_quality("PATRICIA NUNES")
