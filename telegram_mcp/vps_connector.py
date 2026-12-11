"""Interactive setup and launch for Telegram MCP on the VPS."""

import asyncio
import getpass
import json
import os
import re
import sys
import tempfile
from pathlib import Path

STATE = Path("/var/lib/telegram-mcp")
SETTINGS = STATE / "settings.json"
TOOLS = "none+list_chats,get_messages,search_messages,inspect_document"
MCP_BINARY = "/opt/telegram-mcp/upstream/.venv/bin/telegram-mcp"


def save_settings(settings):
    with tempfile.NamedTemporaryFile(
        mode="w", dir=STATE, encoding="utf-8", delete=False
    ) as handle:
        target = Path(handle.name)
        try:
            json.dump(settings, handle)
            handle.close()
            target.replace(SETTINGS)
        finally:
            target.unlink(missing_ok=True)


def choose_sources(settings, folders, dialogs):
    sources = [
        ("folder_ids", folder.id, getattr(folder.title, "text", folder.title))
        for folder in folders
    ] + [("chat_ids", chat_id, title) for chat_id, title in dialogs]
    if folders:
        print("Папка даёт доступ к чатам, которые добавлены или закреплены в ней вручную.")
    for number, (kind, source_id, title) in enumerate(sources, 1):
        marker = "*" if source_id in settings.get(kind, []) else " "
        label = "Папка" if kind == "folder_ids" else "Чат"
        print(f"{marker} {number:4}  {label} {title!r}")
    choice = input(
        "Введи полный список нужных номеров через запятую. Пустая строка закроет доступ: "
    ).strip()
    if choice and not re.fullmatch(r"[1-9][0-9]*(\s*,\s*[1-9][0-9]*)*", choice):
        raise ValueError("Укажи номера строк через запятую.")
    positions = [int(value) for value in choice.split(",")] if choice else []
    if any(position > len(sources) for position in positions):
        raise ValueError("В списке нет одного из указанных номеров.")
    selected = [sources[position - 1] for position in positions]
    return {
        kind: list(
            dict.fromkeys(
                source_id for source_kind, source_id, _ in selected if source_kind == kind
            )
        )
        for kind in ("chat_ids", "folder_ids")
    }


def access_environment(settings):
    chat_ids = settings.get("chat_ids", [])
    folder_ids = settings.get("folder_ids", [])
    if not isinstance(chat_ids, list) or any(
        type(value) is not int or value == 0 for value in chat_ids
    ):
        raise ValueError("В настройках есть некорректный ID чата.")
    if not isinstance(folder_ids, list) or any(
        type(value) is not int or value <= 0 for value in folder_ids
    ):
        raise ValueError("В настройках есть некорректный ID папки.")
    if not chat_ids and not folder_ids:
        raise ValueError("Выбери хотя бы один источник через telegram-mcp-setup.")
    env = {}
    if chat_ids:
        env["TELEGRAM_ALLOWED_CHAT_IDS"] = ",".join(map(str, chat_ids))
    if folder_ids:
        env["TELEGRAM_ALLOWED_FOLDER_IDS"] = ",".join(map(str, folder_ids))
    return env


async def setup():
    import qrcode
    from telethon import TelegramClient
    from telethon.errors import SessionPasswordNeededError
    from telethon.sessions import StringSession
    from telegram_mcp.folder_access import read_folders

    if not sys.stdin.isatty():
        raise ValueError("Запусти настройку в своём SSH-терминале.")
    if SETTINGS.exists():
        settings = json.loads(SETTINGS.read_text())
    else:
        api_id = input("Telegram api_id: ").strip()
        api_hash = getpass.getpass("Telegram api_hash: ").strip()
        if not re.fullmatch(r"[1-9][0-9]*", api_id) or not re.fullmatch(
            r"[0-9a-fA-F]{32}", api_hash
        ):
            raise ValueError(
                "Проверь api_id и api_hash в API development tools на my.telegram.org."
            )
        settings = {"api_id": int(api_id), "api_hash": api_hash, "chat_ids": []}

    client = TelegramClient(
        StringSession(settings.get("session", "")),
        settings["api_id"],
        settings["api_hash"],
        device_model="Telegram MCP VPS",
    )
    await client.connect()
    try:
        if not await client.is_user_authorized():
            qr = await client.qr_login()
            while True:
                print(
                    "В Telegram на телефоне открой Настройки → Устройства → Подключить устройство."
                )
                code = qrcode.QRCode(border=2)
                code.add_data(qr.url)
                code.print_ascii(invert=True)
                try:
                    await qr.wait()
                    break
                except asyncio.TimeoutError:
                    await qr.recreate()
                except SessionPasswordNeededError:
                    await client.sign_in(
                        password=getpass.getpass("Пароль двухэтапной проверки Telegram: ")
                    )
                    break
            settings["session"] = client.session.save()
            settings["chat_ids"] = []
            settings["folder_ids"] = []
            save_settings(settings)
        folders = await read_folders(client)
        dialogs = [(dialog.id, dialog.name) async for dialog in client.iter_dialogs()]
    finally:
        await client.disconnect()

    settings.update(choose_sources(settings, folders, dialogs))
    save_settings(settings)
    print(
        f"Выбрано чатов: {len(settings['chat_ids'])}. Выбрано папок: {len(settings['folder_ids'])}."
    )


def serve():
    settings = json.loads(SETTINGS.read_text())
    scope = access_environment(settings)
    token_file = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "mcp-token"
    token = token_file.read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ValueError("Файл токена MCP не прошёл проверку.")
    env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "LC_ALL") if key in os.environ}
    env.update(
        TELEGRAM_API_ID=str(settings["api_id"]),
        TELEGRAM_API_HASH=settings["api_hash"],
        TELEGRAM_SESSION_STRING=settings["session"],
        TELEGRAM_EXPOSED_TOOLS=TOOLS,
        TELEGRAM_MCP_HTTP_TOKEN=token,
        TELEGRAM_DEVICE_MODEL="Telegram MCP VPS",
        TELEGRAM_TRANSCRIBE="off",
        TELEGRAM_READ_STATUS_CHAT_IDS="",
        PYTHON_DOTENV_DISABLED="1",
    )
    env.update(scope)
    os.execve(
        MCP_BINARY,
        [MCP_BINARY, "--transport", "http", "--host", "127.0.0.1", "--port", "8765"],
        env,
    )


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if sys.argv[1:] == ["setup"]:
            asyncio.run(setup())
        elif sys.argv[1:] == ["serve"]:
            serve()
        elif sys.argv[1:] == ["ready"]:
            if not SETTINGS.is_file():
                sys.exit(1)
            access_environment(json.loads(SETTINGS.read_text()))
        else:
            raise ValueError("Укажи setup или serve.")
    except (OSError, ValueError, KeyError) as error:
        print(f"Telegram MCP: {error}", file=sys.stderr)
        sys.exit(78)
    except KeyboardInterrupt:
        sys.exit(130)
