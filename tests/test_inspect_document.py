import base64
import io
import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pypdf import PdfWriter
from mcp.server.fastmcp import Image
from telethon import types

from telegram_mcp.tools import media

_inspect_document = inspect.unwrap(media.inspect_document)


def _make_dummy_pdf(text: str = "") -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class MockClient:
    def __init__(self, message=None, media_bytes=b""):
        self.message = message
        self.media_bytes = media_bytes

    async def get_messages(self, entity, ids):
        return self.message

    async def download_media(self, msg, file, progress_callback):
        assert file is bytes
        progress_callback(len(self.media_bytes), len(self.media_bytes))
        return self.media_bytes


@pytest.mark.asyncio
async def test_inspect_document_no_media(monkeypatch):
    msg = SimpleNamespace(id=1, media=None)
    client = MockClient(message=msg)
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    result = await _inspect_document(123, 1)
    assert "no attached document" in result


@pytest.mark.asyncio
async def test_inspect_document_image(monkeypatch):
    img_data = b"\x89PNG\r\n\x1a\nfakeimage"
    msg = SimpleNamespace(
        id=2,
        media=object(),
        file=SimpleNamespace(name="photo.png", mime_type="image/png"),
    )
    client = MockClient(message=msg, media_bytes=img_data)
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    result = await _inspect_document(123, 2)
    assert isinstance(result, Image)
    assert result.data == img_data
    assert result._format == "png"


@pytest.mark.asyncio
async def test_inspect_document_text(monkeypatch):
    txt_data = "Hello, world! Multi-language text.".encode("utf-8")
    msg = SimpleNamespace(
        id=3,
        media=object(),
        file=SimpleNamespace(name="notes.txt", mime_type="text/plain"),
    )
    client = MockClient(message=msg, media_bytes=txt_data)
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    result = await _inspect_document(123, 3)
    assert result == "Hello, world! Multi-language text."


@pytest.mark.asyncio
async def test_inspect_document_pdf(monkeypatch):
    pdf_bytes = _make_dummy_pdf()
    msg = SimpleNamespace(
        id=4,
        media=object(),
        file=SimpleNamespace(name="contract.pdf", mime_type="application/pdf"),
    )
    client = MockClient(message=msg, media_bytes=pdf_bytes)
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    # Test PDF without text layer
    result = await _inspect_document(123, 4)
    assert "does not contain a text layer" in result

    # Test PDF with extracted text by mocking PdfReader.pages
    class MockPage:
        def extract_text(self):
            return "Sample Contract Text Line 1"

    class MockReader:
        def __init__(self, stream):
            self.pages = [MockPage()]

    monkeypatch.setattr(media, "PdfReader", MockReader)
    result = await _inspect_document(123, 4)
    assert "Contents of document 'contract.pdf' (1 pages):" in result
    assert "Sample Contract Text Line 1" in result


@pytest.mark.asyncio
async def test_inspect_document_pdf_error(monkeypatch):
    class BrokenReader:
        def __init__(self, stream):
            raise ValueError("Corrupt PDF syntax")

    monkeypatch.setattr(media, "PdfReader", BrokenReader)
    msg = SimpleNamespace(
        id=6,
        media=object(),
        file=SimpleNamespace(name="broken.pdf", mime_type="application/pdf"),
    )
    client = MockClient(message=msg, media_bytes=b"corrupt")
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    result = await _inspect_document(123, 6)
    assert "Error reading PDF" in result


@pytest.mark.asyncio
async def test_inspect_document_unsupported(monkeypatch):
    msg = SimpleNamespace(
        id=5,
        media=object(),
        file=SimpleNamespace(name="archive.zip", mime_type="application/zip"),
    )
    client = MockClient(message=msg, media_bytes=b"zipdata")
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    result = await _inspect_document(123, 5)
    assert "is not currently supported for direct text analysis" in result


def test_inspect_document_is_registered_and_read_only():
    from telegram_mcp import runtime

    registered = {tool.name: tool for tool in runtime.mcp._tool_manager.list_tools()}
    assert "inspect_document" in registered
    assert registered["inspect_document"].annotations.readOnlyHint is True


@pytest.mark.asyncio
async def test_inspect_document_zero_disk_footprint(monkeypatch, tmp_path):
    download_targets = []

    async def mock_download_media(msg, file, progress_callback):
        download_targets.append(file)
        return "Line 1\nLine 2".encode("utf-8")

    client = SimpleNamespace(
        get_messages=AsyncMock(
            return_value=SimpleNamespace(
                id=10,
                media=object(),
                file=SimpleNamespace(name="doc.txt", mime_type="text/plain"),
            )
        ),
        download_media=mock_download_media,
    )
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    before_files = list(tmp_path.iterdir())
    res = await _inspect_document(123, 10)
    after_files = list(tmp_path.iterdir())

    assert res == "Line 1\nLine 2"
    assert download_targets == [bytes]  # Strict RAM-only download
    assert before_files == after_files  # Zero disk pollution


GIF = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF"
WEBP = b"RIFF\x04\x00\x00\x00WEBPVP8 "


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, mime, data, expected",
    [
        ("smile.gif", "image/gif", GIF, "gif"),
        ("renamed.jpg", "image/jpeg", GIF, "gif"),  # declared type is wrong, bytes decide
        ("photo.jpg", "image/jpeg", JPEG, "jpeg"),
        ("sticker.webp", "image/webp", WEBP, "webp"),
    ],
)
async def test_inspect_document_names_the_image_format_from_its_bytes(
    monkeypatch, name, mime, data, expected
):
    msg = SimpleNamespace(id=31, media=object(), file=SimpleNamespace(name=name, mime_type=mime))
    monkeypatch.setattr(media, "get_client", lambda account=None: MockClient(msg, data))
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    result = await _inspect_document(123, 31)

    assert isinstance(result, Image)
    assert result._format == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, mime, data",
    [
        ("scan.bmp", "image/bmp", b"BM6\x00\x00\x00"),
        ("IMG.heic", "image/heic", b"\x00\x00\x00\x18ftypheic"),
    ],
)
async def test_inspect_document_refuses_images_the_claude_api_cannot_take(
    monkeypatch, name, mime, data
):
    msg = SimpleNamespace(id=32, media=object(), file=SimpleNamespace(name=name, mime_type=mime))
    monkeypatch.setattr(media, "get_client", lambda account=None: MockClient(msg, data))
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    result = await _inspect_document(123, 32)

    assert isinstance(result, str)
    assert "supported formats are JPEG, PNG, GIF and WebP" in result


@pytest.mark.asyncio
async def test_inspect_document_does_not_download_a_file_it_cannot_read(monkeypatch):
    msg = SimpleNamespace(
        id=33,
        media=object(),
        file=SimpleNamespace(name="backup.zip", mime_type="application/zip", size=3_145_728),
    )
    client = MockClient(msg, b"zip")
    client.download_media = AsyncMock()
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))

    result = await _inspect_document(123, 33)

    assert "is not currently supported" in result
    client.download_media.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("restricted", ["chat", "message", "ttl", "size"])
async def test_inspect_document_checks_restrictions_before_downloading(monkeypatch, restricted):
    entity = SimpleNamespace(noforwards=restricted == "chat")
    msg = SimpleNamespace(
        noforwards=restricted == "message",
        media=SimpleNamespace(ttl_seconds=5 if restricted == "ttl" else None),
        file=SimpleNamespace(name="notes.txt", mime_type="text/plain", size=5),
    )
    client = MockClient(msg, b"12345")
    client.download_media = AsyncMock()
    monkeypatch.setattr(media, "_INSPECT_MAX_BYTES", 4 if restricted == "size" else 8)
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value=entity))

    result = await _inspect_document(123, 34)

    assert ("too large" if restricted == "size" else "restricted") in result
    client.download_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_inspect_document_aborts_download_when_size_is_unknown(monkeypatch):
    msg = SimpleNamespace(
        media=object(), file=SimpleNamespace(name="notes.txt", mime_type="text/plain")
    )
    monkeypatch.setattr(media, "get_client", lambda account=None: MockClient(msg, b"12345"))
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))
    monkeypatch.setattr(media, "_INSPECT_MAX_BYTES", 4)

    assert "too large" in await _inspect_document(123, 34)


@pytest.mark.asyncio
@pytest.mark.parametrize("scan", [False, True])
async def test_attachment_range_reads_an_opaque_file_beyond_preview_limit(monkeypatch, scan):
    size = 9 * 1024 * 1024
    document = types.Document(
        id=71,
        access_hash=0,
        file_reference=b"",
        date=None,
        mime_type="application/octet-stream",
        size=size,
        dc_id=1,
        attributes=[],
    )
    message = SimpleNamespace(
        media=types.MessageMediaDocument(document=document),
        file=SimpleNamespace(name="data.example", mime_type=document.mime_type, size=size),
    )
    client = MockClient(message)
    client.download_media = AsyncMock(side_effect=AssertionError("full download"))
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(media, "resolve_entity", AsyncMock(return_value="entity"))
    monkeypatch.setattr(media._runtime, "is_folder_access_enabled", lambda: scan)
    monkeypatch.delenv("TELEGRAM_FILTER_SECRETS", raising=False)
    blob = bytes(range(256)) * (size // 256)
    requests = []

    def iter_download(attachment, **kwargs):
        assert attachment is message.media
        assert kwargs["limit"] == 1
        requests.append(kwargs)

        async def chunks():
            start = kwargs["offset"]
            yield memoryview(blob)[start : start + kwargs["chunk_size"]]

        class Stream:
            def __init__(self):
                self.chunks = chunks()

            async def __anext__(self):
                return await anext(self.chunks)

            async def close(self):
                await self.chunks.aclose()

        return Stream()

    monkeypatch.setattr(client, "iter_download", iter_download, raising=False)
    offset = size - 13
    first = json.loads(await _inspect_document(123, 9, offset=offset, length=7))
    last = json.loads(await _inspect_document(123, 9, offset=first["next_offset"], length=7))

    assert first["attachment_id"] == last["attachment_id"] == "71"
    assert first["encoding"] == last["encoding"] == "base64"
    assert (
        base64.b64decode(first["untrusted_bytes"]) + base64.b64decode(last["untrusted_bytes"])
        == blob[offset:]
    )
    assert last["next_offset"] is None
    assert requests[0]["offset"] <= offset and requests[0]["offset"] > media._INSPECT_MAX_BYTES
    client.download_media.assert_not_awaited()

    if scan:
        credential = b"\npassword=fixture\n"
        blob = blob[: offset - 5] + credential + blob[offset - 5 + len(credential) :]
        result = await _inspect_document(123, 9, offset=offset, length=7)
        assert "withheld this range" in result
