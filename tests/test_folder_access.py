import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import functions, types, utils

from telegram_mcp import folder_access, runner, runtime
from telegram_mcp.folder_access import AccessibleFolder, FolderAccess, fetch_selected_folders
from telegram_mcp.tools import chats, folders, messages

TITLE = types.TextWithEntities(text="To read", entities=[])


def input_user(user_id):
    return types.InputPeerUser(user_id=user_id, access_hash=0)


class FolderClient:
    def __init__(self, filters=()):
        self.filters = list(filters)
        self.get_me = AsyncMock(return_value=types.User(id=440))

    async def __call__(self, request, *, flood_sleep_threshold):
        assert isinstance(request, functions.messages.GetDialogFiltersRequest)
        assert flood_sleep_threshold == 0
        return types.messages.DialogFilters(filters=self.filters)


def folder(folder_id, members):
    return types.DialogFilter(
        id=folder_id,
        title=TITLE,
        include_peers=[input_user(member) for member in members],
        pinned_peers=[],
        exclude_peers=[],
    )


@pytest.mark.asyncio
async def test_selected_folders_use_explicit_peers_and_per_folder_exclusions():
    channel = types.InputPeerChannel(channel_id=900, access_hash=0)
    first = folder(2, [10, 11])
    first.include_peers.append(types.InputPeerSelf())
    first.pinned_peers = [channel, input_user(12)]
    first.exclude_peers = [input_user(11), input_user(12)]
    first.broadcasts = True
    second = types.DialogFilterChatlist(
        id=5, title=TITLE, include_peers=[input_user(12)], pinned_peers=[]
    )
    client = FolderClient([first, second, folder(3, [88]), types.DialogFilterDefault()])

    assert await fetch_selected_folders(client, frozenset({2, 5})) == (
        AccessibleFolder(2, "To read", frozenset({10, 440, utils.get_peer_id(channel)})),
        AccessibleFolder(5, "To read", frozenset({12})),
    )
    client.get_me.assert_awaited_once()
    assert await fetch_selected_folders(client, frozenset({999})) == ()


@pytest.mark.parametrize("value", ["all", "-1", "0", "3,", "2, all"])
def test_invalid_folder_configuration_cannot_open_an_unrestricted_server(value):
    with pytest.raises(ValueError, match="positive folder IDs"):
        FolderAccess(value)


def test_empty_or_expired_folder_access_denies_all(monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: 0.0)
    monkeypatch.setattr(folder_access, "time", clock)
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "")
    policy = FolderAccess("2,5")
    monkeypatch.setattr(runtime, "folder_access", policy)
    assert runtime.is_chat_allowlist_enabled()
    assert not runtime.is_chat_allowed(11)
    policy.update((AccessibleFolder(2, "To read", frozenset({11})),))
    assert runtime.is_chat_allowed(11)
    assert len(runtime.get_access_folders()) == 1
    clock.monotonic = lambda: 100.0
    assert runtime.get_effective_allowed_chat_ids() == set()
    assert runtime.get_access_folders() == ()


@pytest.mark.asyncio
async def test_sync_applies_addition_removal_and_failed_refresh(monkeypatch):
    policy = FolderAccess("2")
    monkeypatch.setattr(runtime, "folder_access", policy)
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "77")
    client = FolderClient([folder(2, [10, 11])])
    connect = AsyncMock(side_effect=[None, None, OSError()])
    monkeypatch.setattr(runner, "ensure_connected", connect)
    seen = []

    async def advance(_delay):
        seen.append((runtime.get_effective_allowed_chat_ids(), runtime.get_access_folders()))
        client.filters = [folder(2, [11, 12])]
        if len(seen) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(
        runner, "asyncio", SimpleNamespace(wait_for=asyncio.wait_for, sleep=advance)
    )
    with pytest.raises(asyncio.CancelledError):
        await runner._sync_folder_access(policy, client)

    assert seen == [
        ({10, 11, 77}, (AccessibleFolder(2, "To read", frozenset({10, 11})),)),
        ({11, 12, 77}, (AccessibleFolder(2, "To read", frozenset({11, 12})),)),
        ({77}, ()),
    ]


@pytest.mark.asyncio
async def test_folder_scope_lists_only_accessible_chats_and_refuses_other_reads(monkeypatch):
    policy = FolderAccess("2")
    policy.update((AccessibleFolder(2, "To read", frozenset({10})),))
    monkeypatch.setattr(runtime, "folder_access", policy)
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "77")

    class Client:
        async def iter_dialogs(self, **kwargs):
            for user_id in (55, 10, 77):
                yield SimpleNamespace(entity=types.User(id=user_id, first_name=f"chat {user_id}"))

    monkeypatch.setattr(runtime, "clients", {"default": Client()})
    monkeypatch.setattr(chats, "ensure_connected", AsyncMock())
    listed = await chats.list_chats(limit=2)
    assert "chat 10" in listed and "chat 77" in listed and "chat 55" not in listed

    policy.update((AccessibleFolder(2, "To read", frozenset({55})),))
    listed = await chats.list_chats(limit=1)
    assert "chat 55" in listed and "chat 10" not in listed
    assert "restricted by privacy policy" in await messages.get_messages(10)
    assert "restricted by privacy policy" in await messages.search_messages(10, "example")


@pytest.mark.asyncio
async def test_mcp_lists_selected_folders_and_all_chats_in_one_folder(monkeypatch):
    policy = FolderAccess("2,5,7")
    reading = AccessibleFolder(2, "Reading", frozenset(range(100, 125)))
    news = AccessibleFolder(5, "News", frozenset({124, 125}))
    empty = AccessibleFolder(7, "Empty", frozenset())
    policy.update((reading, news, empty))
    monkeypatch.setattr(runtime, "folder_access", policy)
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "77")
    monkeypatch.setenv("TELEGRAM_BLOCKED_CHAT_IDS", "101")

    class Client:
        async def iter_dialogs(self, **kwargs):
            for user_id in (77, 88, 125, *range(100, 125)):
                yield SimpleNamespace(entity=types.User(id=user_id, first_name=f"chat {user_id}"))

    monkeypatch.setattr(runtime, "clients", {"default": Client()})
    monkeypatch.setattr(chats, "ensure_connected", AsyncMock())
    directory = json.loads(await folders.list_folders())
    assert directory == {
        "folders": [
            {"id": 2, "title": "Reading"},
            {"id": 5, "title": "News"},
            {"id": 7, "title": "Empty"},
        ],
        "count": 3,
    }
    result = json.loads(await chats.list_chats(folder_id=2))["results"]
    assert {entry["chat_id"] for entry in result} == set(range(100, 125)) - {101}
    assert result[-1]["folders"] == [{"id": 2, "title": "Reading"}, {"id": 5, "title": "News"}]
    result = json.loads(await chats.list_chats(folder_id=5, limit=1))["results"]
    assert [entry["chat_id"] for entry in result] == [125]
    assert "No chats" in await chats.list_chats(folder_id=7)
    assert "unavailable" in await chats.list_chats(folder_id=9)
    result = json.loads(await chats.list_chats())["results"]
    direct = next(entry for entry in result if entry["chat_id"] == 77)
    assert direct["folders"] == []

    policy.clear()
    assert json.loads(await folders.list_folders()) == {"count": 0, "folders": []}
    assert "unavailable" in await chats.list_chats(folder_id=2)
    assert json.loads(await chats.list_chats())["results"][0]["chat_id"] == 77


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        (
            "all",
            {"list_folders", "list_chats", "get_messages", "search_messages", "inspect_document"},
        ),
        (
            "none+list_chats,get_messages,search_messages,inspect_document,send_message",
            {"list_chats", "get_messages", "search_messages", "inspect_document"},
        ),
    ],
)
def test_folder_mode_intersects_read_only_tools_with_configuration(
    monkeypatch, configured, expected
):
    monkeypatch.setenv("TELEGRAM_ALLOWED_FOLDER_IDS", "2,5")
    monkeypatch.setenv("TELEGRAM_EXPOSED_TOOLS", configured)
    monkeypatch.setattr(runtime, "folder_access", None)
    monkeypatch.setattr(runner.sys, "argv", ["telegram-mcp"])
    monkeypatch.setattr(runner, "_main", AsyncMock())
    monkeypatch.setattr(runner, "_configure_allowed_roots_from_cli", lambda argv: None)
    monkeypatch.setattr(runner._transcription, "validate_transcription_config", lambda: None)
    monkeypatch.setattr(
        runtime.mcp._tool_manager, "_tools", runtime.mcp._tool_manager._tools.copy()
    )

    runner.main()

    assert runtime.folder_access.folder_ids == {2, 5}
    tools = runtime.mcp._tool_manager.list_tools()
    assert {tool.name for tool in tools} == expected
    assert all(tool.annotations.readOnlyHint for tool in tools)
