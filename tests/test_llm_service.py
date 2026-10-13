"""Pruebas unitarias para el servicio LLM de Google Gemini y cálculo de similitud."""

import pytest
from unittest.mock import MagicMock, patch
from app.services.llm_service import LLMService


@pytest.mark.asyncio
async def test_llm_adaptive_prompting_solo_streamer():
    """Valida que con 0 o 1 espectador se genere un ancla narrativa sin preguntas al chat."""
    service = LLMService(api_key="")
    service.api_key = "mock_key"

    mock_response = MagicMock()
    mock_response.text = "Pensando en voz alta: deberíamos explorar la cueva antes de que anochezca en el mapa."
    mock_response.usage_metadata.total_token_count = 35

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = mock_response
    service._client = mock_client

    result = await service.generate_suggestion(viewers=0, recent_chat=[])
    assert result["tipo"] == "ancla_narrativa"
    assert "Pensando en voz alta" in result["texto"]
    assert result["tokens_usados"] == 35


@pytest.mark.asyncio
async def test_llm_adaptive_prompting_active_stream():
    """Valida que con 2 o más espectadores se genere un rompehielos para dinamizar el chat."""
    service = LLMService(api_key="")
    service.api_key = "mock_key"

    mock_response = MagicMock()
    mock_response.text = "Oigan en el chat, ¿ustedes elegirían la espada de fuego o el escudo de hielo?"
    mock_response.usage_metadata.total_token_count = 28

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = mock_response
    service._client = mock_client

    recent_chat = [{"autor": "Viewer1", "texto": "buena partida"}]
    result = await service.generate_suggestion(viewers=5, recent_chat=recent_chat)
    assert result["tipo"] == "rompehielos"
    assert "Oigan en el chat" in result["texto"]
    assert result["tokens_usados"] == 28


@pytest.mark.asyncio
async def test_llm_fallback_when_no_api_key():
    """Asegura que si no hay API Key configurada, devuelva sugerencias predeterminadas sin crashear."""
    service = LLMService(api_key="")
    assert service._client is None

    # Modo solo
    res_solo = await service.generate_suggestion(viewers=1, recent_chat=[])
    assert res_solo["tipo"] == "ancla_narrativa"
    assert len(res_solo["texto"]) > 10

    # Modo con audiencia
    res_group = await service.generate_suggestion(viewers=10, recent_chat=[])
    assert res_group["tipo"] == "rompehielos"
    assert len(res_group["texto"]) > 10


@pytest.mark.asyncio
async def test_semantic_similarity_calculation():
    """Valida el cálculo de similitud semántica con textos idénticos y disímiles."""
    service = LLMService(api_key="")

    # 1. Textos idénticos deben tener similitud 1.0
    s1 = "Comenta cuál es tu arma favorita en el juego"
    score_identical = await service.compute_similarity(s1, s1)
    assert score_identical >= 0.99

    # 2. Textos similares semánticamente
    s2 = "Oigan chicos, ¿cuál es su arma preferida en este juego?"
    score_similar = await service.compute_similarity(s1, s2)
    assert score_similar > 0.50

    # 3. Textos completamente ajenos
    s3 = "La receta del pastel de manzana requiere harina y azúcar"
    score_diff = await service.compute_similarity(s1, s3)
    assert score_diff < 0.30

    # 4. Texto vacío
    assert await service.compute_similarity("", s1) == 0.0
