"""
Tests: Web Worker — unit tests with mocked HTTP
"""
import pytest
import sys, os, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from unittest.mock import patch, AsyncMock, MagicMock
from agents.a2a_protocol import A2ATask


@pytest.fixture(autouse=True)
def mock_ollama():
    with patch("tools.ollama_client.ollama_chat", new_callable=AsyncMock) as m:
        m.return_value = "Mocked web summary"
        yield m


FAKE_SEARCH_HTML = """
<html><body>
<div class="result">
  <a class="result__title">Python Programming Guide</a>
  <span class="result__snippet">Learn Python from scratch with examples.</span>
  <span class="result__url">python.org</span>
</div>
</body></html>
"""

FAKE_PAGE_HTML = """
<html><body>
<h1>Article Title</h1>
<p>This is the main content of the article.</p>
</body></html>
"""


@pytest.mark.asyncio
async def test_search_and_summarize():
    from agents.worker_web import search_and_summarize

    mock_response = MagicMock()
    mock_response.text = FAKE_SEARCH_HTML
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=mock_response)
        mock_client_cls.return_value = mock_client

        task = A2ATask(task_type="web", action="search_and_summarize",
                       params={"query": "python tutorial"})
        result = await search_and_summarize(task)

    assert result.status == "success"
    assert len(result.data["results"]) >= 1


@pytest.mark.asyncio
async def test_search_no_query():
    from agents.worker_web import search_and_summarize
    task = A2ATask(task_type="web", action="search_and_summarize", params={})
    result = await search_and_summarize(task)
    assert result.status == "error"


@pytest.mark.asyncio
async def test_fetch_and_summarize():
    from agents.worker_web import fetch_and_summarize

    mock_response = MagicMock()
    mock_response.text = FAKE_PAGE_HTML
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client_cls.return_value = mock_client

        task = A2ATask(task_type="web", action="fetch_and_summarize",
                       params={"url": "https://example.com"})
        result = await fetch_and_summarize(task)

    assert result.status == "success"
    assert result.data["chars_fetched"] > 0


@pytest.mark.asyncio
async def test_download_no_url():
    from agents.worker_web import download_file
    task = A2ATask(task_type="web", action="download_file",
                   params={}, requires_approval=True)
    result = await download_file(task)
    assert result.status == "error"
    assert "No URL" in result.error
