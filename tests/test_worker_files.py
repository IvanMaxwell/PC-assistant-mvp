"""
Tests: File Worker — unit tests with mocked filesystem
"""
import pytest
import sys, os, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from unittest.mock import patch, AsyncMock
from agents.a2a_protocol import A2ATask


@pytest.fixture(autouse=True)
def mock_ollama():
    with patch("tools.ollama_client.ollama_chat", new_callable=AsyncMock) as m:
        m.return_value = "Mocked file summary"
        yield m


@pytest.mark.asyncio
async def test_find_large_files_real_tempdir():
    """Creates a real temp file to test scanning logic."""
    from agents.worker_files import find_large_files

    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a fake 'large' file (we'll lower the threshold)
        test_file = os.path.join(tmpdir, "bigfile.bin")
        with open(test_file, "wb") as f:
            f.write(b"x" * 1024)  # 1KB

        task = A2ATask(
            task_type="files", action="find_large_files",
            params={"directory": tmpdir, "min_size_mb": 0.0005}  # 0.5KB threshold
        )
        result = await find_large_files(task)

    assert result.status == "success"
    assert len(result.data["files"]) >= 1
    assert result.data["files"][0]["name"] == "bigfile.bin"


@pytest.mark.asyncio
async def test_list_directory_real():
    from agents.worker_files import list_directory

    with tempfile.TemporaryDirectory() as tmpdir:
        open(os.path.join(tmpdir, "file1.txt"), "w").close()
        os.mkdir(os.path.join(tmpdir, "subdir"))

        task = A2ATask(task_type="files", action="list_directory",
                       params={"directory": tmpdir})
        result = await list_directory(task)

    assert result.status == "success"
    assert result.data["count"] == 2
    names = [i["name"] for i in result.data["items"]]
    assert "file1.txt" in names
    assert "subdir" in names


@pytest.mark.asyncio
async def test_list_directory_not_found():
    from agents.worker_files import list_directory
    task = A2ATask(task_type="files", action="list_directory",
                   params={"directory": "/nonexistent/path/xyz"})
    result = await list_directory(task)
    assert result.status == "error"
    assert "not found" in result.error


@pytest.mark.asyncio
async def test_delete_file_real():
    from agents.worker_files import delete_file

    with tempfile.TemporaryDirectory() as tmpdir:
        test_file = os.path.join(tmpdir, "deleteme.txt")
        with open(test_file, "w") as f:
            f.write("hello")

        task = A2ATask(task_type="files", action="delete_file",
                       params={"path": test_file}, requires_approval=True)
        result = await delete_file(task)

    assert result.status == "success"
    assert not os.path.exists(test_file)


@pytest.mark.asyncio
async def test_delete_file_not_found():
    from agents.worker_files import delete_file
    task = A2ATask(task_type="files", action="delete_file",
                   params={"path": "/tmp/doesnotexist_abc123.txt"}, requires_approval=True)
    result = await delete_file(task)
    assert result.status == "error"
    assert "not found" in result.error
