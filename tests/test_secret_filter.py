import json

import pytest
from mcp.types import CallToolRequest, CallToolResult, ImageContent, ServerResult, TextContent

from telegram_mcp import runtime, secret_filter
from telegram_mcp.folder_access import FolderAccess
from telegram_mcp.secret_filter import contains_secret


@pytest.mark.parametrize(
    "value",
    [
        "Первая строка\nTELEGRAM_API_HASH='example-not-a-real-value'",
        "Пароль от VPS: `example-only`",
        "export SECRET_KEY_BASE=example-only",
        "PGPASSWORD=example-only",
        "OTP: 123456",
        "Authorization%3A%20Bearer%20example-token",
        "postgresql://test:example%40text@db.example.org/tools",
        "-----BEGIN OPENSSH PRIVATE KEY-----\nexample\n-----END OPENSSH PRIVATE KEY-----",
        "```dotenv\nCUSTOM_VARIABLE=example-only\n```",
        "abcdef " + "ghp_" + "0" * 36,
        "abc " + "sk-proj-" + "Z" * 24,
        "123456789:" + "Z" * 35,
        "1" + "Z" * 351 + "=",
        {"nested": [{"clientSecret": "example"}]},
        {"text": json.dumps({"nested": "note\nACCESS_TOKEN=example"})},
    ],
)
def test_common_credential_formats_are_detected(value):
    assert contains_secret(value)


@pytest.mark.parametrize(
    "value",
    [
        "The team will rotate tokens next week.",
        "Как поменять пароль?",
        "TELEGRAM_API_HASH=''",
        "PORT=8765",
        "https://example.org/docs?topic=authentication",
        {"folders": [{"id": 5, "title": "Privacy and access"}]},
    ],
)
def test_ordinary_content_passes(value):
    assert not contains_secret(value)


def test_oversized_response_is_withheld(monkeypatch):
    monkeypatch.setattr(secret_filter, "_MAX_TEXT", 10)
    assert contains_secret(["one", "two", "three", "four"])


@pytest.fixture
def call_result(monkeypatch):
    monkeypatch.delenv("TELEGRAM_FILTER_SECRETS", raising=False)
    monkeypatch.setattr(runtime, "folder_access", FolderAccess("2"))

    async def call(response):
        async def original(req):
            return ServerResult(response)

        handlers = runtime.mcp._mcp_server.request_handlers
        monkeypatch.setitem(handlers, CallToolRequest, original)
        runtime._install_annotation_hook()
        return (await handlers[CallToolRequest](None)).root

    return call


@pytest.mark.asyncio
@pytest.mark.parametrize("location", ["text", "structured", "metadata", "media"])
async def test_response_filter_replaces_all_output_copies(call_result, location):
    marker = "synthetic_test_value_12345"
    kwargs = {
        "content": [TextContent(type="text", text="A safe-looking message")],
        "structuredContent": {"caption": "regular results"},
        "_meta": {"count": 1},
    }
    if location == "text":
        kwargs["content"] = [TextContent(type="text", text=f"here is the password: {marker}")]
    elif location == "structured":
        kwargs["structuredContent"] = {"password": marker}
    elif location == "metadata":
        kwargs["_meta"] = {"access_token": marker}
    else:
        kwargs["content"] = [ImageContent(type="image", data="Zm9v", mimeType="image/png")]

    result = await call_result(CallToolResult(**kwargs))
    assert result.isError is True
    assert result.structuredContent is None
    assert result.meta is None
    assert len(result.content) == 1
    assert "withheld" in result.content[0].text
    assert marker not in result.model_dump_json()


@pytest.mark.asyncio
async def test_safe_result_keeps_text_and_structure(call_result):
    result = await call_result(
        CallToolResult(
            content=[TextContent(type="text", text="Release notes")],
            structuredContent={"folder_id": 2},
        )
    )
    assert not result.isError
    assert result.content[0].text == "Release notes"
    assert result.structuredContent == {"folder_id": 2}


@pytest.mark.asyncio
async def test_scanner_error_does_not_send_original_response(call_result, monkeypatch):
    def broken_scanner(_value):
        raise RuntimeError("scanner symptom")

    monkeypatch.setattr(runtime, "contains_secret", broken_scanner)
    result = await call_result(
        CallToolResult(content=[TextContent(type="text", text="unscanned response")])
    )
    assert result.isError
    assert "unscanned response" not in result.model_dump_json()
    assert "scanner symptom" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_other_modes_can_enable_filter_explicitly(call_result, monkeypatch):
    monkeypatch.setattr(runtime, "folder_access", None)
    unfiltered = CallToolResult(content=[TextContent(type="text", text="PASSWORD=example-only")])
    assert not (await call_result(unfiltered)).isError

    monkeypatch.setenv("TELEGRAM_FILTER_SECRETS", "1")
    assert (await call_result(unfiltered)).isError
