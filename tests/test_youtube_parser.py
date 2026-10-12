"""Pruebas unitarias para el extractor de URLs e IDs de YouTube."""

import pytest
from app.services.chat_service import extract_video_id


def test_extract_video_id_valid_formats():
    """Valida la extracción correcta en todos los formatos estándar de URLs de YouTube."""
    expected_id = "dQw4w9WgXcQ"

    # 1. URL estándar de visualización
    assert extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == expected_id

    # 2. URL corta youtu.be
    assert extract_video_id("https://youtu.be/dQw4w9WgXcQ") == expected_id

    # 3. URL de transmisión directa /live/
    assert extract_video_id("https://www.youtube.com/live/dQw4w9WgXcQ") == expected_id

    # 4. URL de embebido /embed/
    assert extract_video_id("https://www.youtube.com/embed/dQw4w9WgXcQ") == expected_id

    # 5. ID crudo de 11 caracteres
    assert extract_video_id("dQw4w9WgXcQ") == expected_id

    # 6. ID con espacios accidentales alrededor (error común de copiar/pegar)
    assert extract_video_id("   dQw4w9WgXcQ   ") == expected_id


def test_extract_video_id_with_query_params():
    """Valida que parámetros adicionales (tiempo, share, tracking) se descarten limpiamente."""
    expected_id = "dQw4w9WgXcQ"
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=120s&feature=shared&ab_channel=Artist"
    assert extract_video_id(url) == expected_id

    short_url = "https://youtu.be/dQw4w9WgXcQ?si=abcdef123456&t=15"
    assert extract_video_id(short_url) == expected_id


def test_extract_video_id_rejects_channel_urls():
    """Asegura que si un usuario no técnico pega el enlace a un canal, se le explique el error."""
    with pytest.raises(ValueError) as exc_info:
        extract_video_id("https://www.youtube.com/@StreamerFamoso")
    assert "enlace de un canal" in str(exc_info.value)

    with pytest.raises(ValueError) as exc_info:
        extract_video_id("https://www.youtube.com/channel/UC1234567890abcdef")
    assert "enlace de un canal" in str(exc_info.value)


def test_extract_video_id_invalid_inputs():
    """Asegura el rechazo de textos vacíos, enlaces a otras webs o IDs malformados."""
    with pytest.raises(ValueError):
        extract_video_id("")

    with pytest.raises(ValueError):
        extract_video_id("   ")

    with pytest.raises(ValueError):
        extract_video_id("https://twitch.tv/streamer")

    with pytest.raises(ValueError):
        extract_video_id("id_corto")  # Menos de 11 caracteres
