"""Read access from explicitly selected members of Telegram chat folders."""

import re
import time
from dataclasses import dataclass

from telethon import functions, types, utils

FOLDER_REFRESH_SECONDS = 60
FOLDER_REQUEST_TIMEOUT = 10
FOLDER_READ_TOOLS = frozenset(
    {"list_folders", "list_chats", "get_messages", "search_messages", "inspect_document"}
)


@dataclass(frozen=True)
class AccessibleFolder:
    id: int
    title: str
    chat_ids: frozenset[int]


class FolderAccess:
    def __init__(self, value: str):
        value = value.strip()
        if value and not re.fullmatch(r"[1-9][0-9]*(\s*,\s*[1-9][0-9]*)*", value):
            raise ValueError("TELEGRAM_ALLOWED_FOLDER_IDS must contain positive folder IDs.")
        self.folder_ids = (
            frozenset(int(folder_id) for folder_id in value.split(",")) if value else frozenset()
        )
        self._folders: tuple[AccessibleFolder, ...] = ()
        self._chat_ids: frozenset[int] = frozenset()
        self._expires_at = 0.0

    def update(self, folders: tuple[AccessibleFolder, ...]) -> None:
        self._folders = folders
        self._chat_ids = frozenset(chat_id for folder in folders for chat_id in folder.chat_ids)
        self._expires_at = time.monotonic() + FOLDER_REFRESH_SECONDS + FOLDER_REQUEST_TIMEOUT

    def clear(self) -> None:
        self._expires_at = 0.0
        self._folders = ()
        self._chat_ids = frozenset()

    def folders(self) -> tuple[AccessibleFolder, ...]:
        return self._folders if time.monotonic() < self._expires_at else ()

    def chat_ids(self) -> frozenset[int]:
        return self._chat_ids if time.monotonic() < self._expires_at else frozenset()


async def read_folders(client):
    result = await client(functions.messages.GetDialogFiltersRequest(), flood_sleep_threshold=0)
    return [
        folder
        for folder in result.filters
        if isinstance(folder, (types.DialogFilter, types.DialogFilterChatlist))
    ]


async def fetch_selected_folders(
    client, folder_ids: frozenset[int]
) -> tuple[AccessibleFolder, ...]:
    folders = [folder for folder in await read_folders(client) if folder.id in folder_ids]
    own_id = None

    async def marked_ids(peers):
        nonlocal own_id
        ids = set()
        for peer in peers:
            if isinstance(peer, types.InputPeerSelf):
                if own_id is None:
                    own_id = (await client.get_me()).id
                ids.add(own_id)
            else:
                ids.add(utils.get_peer_id(peer))
        return ids

    selected = []
    for folder in folders:
        explicit = await marked_ids(folder.include_peers + folder.pinned_peers)
        excluded = await marked_ids(getattr(folder, "exclude_peers", ()))
        title = getattr(folder.title, "text", folder.title)
        selected.append(AccessibleFolder(folder.id, title, frozenset(explicit - excluded)))
    return tuple(selected)
