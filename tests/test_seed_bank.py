"""Pruebas unitarias para el Banco Semilla Frío (Offline Seed Bank)."""

import pytest
from app.core.seed_bank import (
    SEED_BANK,
    get_seed_suggestions,
    get_random_seed_suggestion,
    get_all_seed_categories,
)


def test_seed_bank_structure_and_categories():
    """Valida que el catálogo offline contenga todas las categorías requeridas y un volumen robusto de preguntas."""
    categories = get_all_seed_categories()
    expected_categories = [
        "gaming_general",
        "gaming_competitive",
        "gaming_story",
        "just_chatting",
        "creative_tech",
    ]

    for cat in expected_categories:
        assert cat in categories, f"Categoría faltante: {cat}"
        assert "ancla_narrativa" in SEED_BANK[cat]
        assert "rompehielos" in SEED_BANK[cat]
        assert len(SEED_BANK[cat]["ancla_narrativa"]) >= 5
        assert len(SEED_BANK[cat]["rompehielos"]) >= 4

    total_suggestions = sum(
        len(SEED_BANK[c]["ancla_narrativa"]) + len(SEED_BANK[c]["rompehielos"])
        for c in categories
    )
    # Debe contar con al menos 50 sugerencias totales
    assert total_suggestions >= 50


def test_get_random_seed_suggestion_solo_vs_active():
    """Verifica que el selector aleatorio devuelva textos acordes a la audiencia (ancla vs rompehielos)."""
    # Audiencia 0-1 (Solo) -> Debe devolver ancla narrativa
    sug_solo = get_random_seed_suggestion(category="gaming_general", is_solo=True)
    assert isinstance(sug_solo, str) and len(sug_solo) > 15
    assert sug_solo in SEED_BANK["gaming_general"]["ancla_narrativa"]

    # Audiencia 2+ (Activa) -> Debe devolver rompehielos
    sug_active = get_random_seed_suggestion(category="gaming_general", is_solo=False)
    assert isinstance(sug_active, str) and len(sug_active) > 15
    assert sug_active in SEED_BANK["gaming_general"]["rompehielos"]


def test_get_random_seed_suggestion_exclusion():
    """Verifica que el selector excluya las sugerencias ya emitidas recientemente."""
    pool = SEED_BANK["gaming_competitive"]["ancla_narrativa"]
    exclude_all_but_one = pool[:-1]
    expected_last = pool[-1]

    chosen = get_random_seed_suggestion(
        category="gaming_competitive",
        is_solo=True,
        exclude=exclude_all_but_one
    )
    assert chosen == expected_last


def test_fallback_for_unknown_category():
    """Asegura que ante una categoría desconocida, el sistema use 'gaming_general' como fallback sin fallar."""
    sug = get_random_seed_suggestion(category="categoria_inexistente_xyz", is_solo=True)
    assert isinstance(sug, str) and len(sug) > 10
    assert sug in SEED_BANK["gaming_general"]["ancla_narrativa"]
