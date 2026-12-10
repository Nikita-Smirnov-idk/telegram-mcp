from types import SimpleNamespace

import pytest

from telegram_mcp.vps_connector import access_environment, choose_sources


def test_menu_selects_folders_and_chats_without_mixing_ids(monkeypatch, capsys):
    folders = [SimpleNamespace(id=7, title=SimpleNamespace(text="Новости"))]
    dialogs = [(7, "Личный чат"), (-1009, "Канал")]
    monkeypatch.setattr("builtins.input", lambda prompt: "1,3,1")

    chosen = choose_sources({"chat_ids": [7]}, folders, dialogs)

    assert chosen == {"chat_ids": [-1009], "folder_ids": [7]}
    assert access_environment(chosen) == {
        "TELEGRAM_ALLOWED_CHAT_IDS": "-1009",
        "TELEGRAM_ALLOWED_FOLDER_IDS": "7",
    }
    listing = capsys.readouterr().out
    assert "1  Папка 'Новости'" in listing
    assert "*    2  Чат 'Личный чат'" in listing


def test_legacy_and_folder_only_access():
    assert access_environment({"chat_ids": [11]}) == {"TELEGRAM_ALLOWED_CHAT_IDS": "11"}
    assert access_environment({"folder_ids": [7]}) == {"TELEGRAM_ALLOWED_FOLDER_IDS": "7"}


def test_empty_selection_prevents_starting_the_connector(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    selected = choose_sources({"chat_ids": [11]}, [], [(11, "Личный чат")])
    assert selected == {"chat_ids": [], "folder_ids": []}
    with pytest.raises(ValueError, match="Выбери хотя бы один источник"):
        access_environment(selected)


@pytest.mark.parametrize(
    "settings", [{"folder_ids": [0]}, {"folder_ids": [True]}, {"chat_ids": "all"}]
)
def test_invalid_access_settings_fail_closed(settings):
    with pytest.raises(ValueError):
        access_environment(settings)
