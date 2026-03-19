"""
Tests: Ollama client — connectivity and fallback behavior
"""
import pytest
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from unittest.mock import patch, AsyncMock, MagicMock


@pytest.mark.asyncio
async def test_ollama_chat_success():
    from tools.ollama_client import ollama_chat

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "message": {"content": "This is a test response"}
    }
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_response)
        mock_cls.return_value = mock_client

        result = await ollama_chat("Hello", system="You are helpful")

    assert result == "This is a test response"


@pytest.mark.asyncio
async def test_ollama_chat_offline_fallback():
    """When Ollama is offline, should return a graceful fallback string, not raise."""
    import httpx
    from tools.ollama_client import ollama_chat

    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(side_effect=httpx.ConnectError("refused"))
        mock_cls.return_value = mock_client

        result = await ollama_chat("Hello")

    assert "offline" in result.lower() or "ollama" in result.lower()


@pytest.mark.asyncio
async def test_ollama_health_online():
    from tools.ollama_client import check_ollama_health

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "models": [{"name": "phi4:latest"}]
    }
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_cls.return_value = mock_client

        result = await check_ollama_health()

    assert result["online"] is True
    assert result["target_model_available"] is True


@pytest.mark.asyncio
async def test_ollama_health_offline():
    import httpx
    from tools.ollama_client import check_ollama_health

    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("refused"))
        mock_cls.return_value = mock_client

        result = await check_ollama_health()

    assert result["online"] is False
    assert "error" in result
