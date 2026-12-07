"""Notification channels: config model, routing, Telegram chat detection, CLI and interface."""

import asyncio

import httpx
import pytest
from textual.widgets import Button, DataTable, Input, SelectionList, Static

from ebaywatch import cli
from ebaywatch import config as config_mod
from ebaywatch import notifiers as notifiers_mod
from ebaywatch.cli import template_text
from ebaywatch.config import Config, NotificationChannel, NotificationSettings
from ebaywatch.models import Listing
from ebaywatch.notifiers import Dispatcher, send_test, telegram_detect_chats
from ebaywatch.tui.app import EbayWatchApp
from ebaywatch.tui.screens import ChannelFormScreen

from .test_engine import FakeSource
from .test_tui import settle

TOKEN = "123456789:" + "A" * 35          # fake token with the real format


def update(chat_id, **chat):
    return {"update_id": 1, "message": {"chat": {"id": chat_id, **chat}, "text": "/start"}}


# ------------------------------------------------------------------ config model
def test_legacy_single_discord_telegram_are_migrated():
    settings = NotificationSettings.from_dict({
        "discord": {"webhook_url": "https://discord.com/api/webhooks/1/abc"},
        "telegram": {"bot_token": TOKEN, "chat_id": "42"},
    })
    assert [(c.kind, c.name) for c in settings.channels] == [("discord", "Discord"), ("telegram", "Telegram")]
    data = settings.to_dict()
    assert "discord" not in data and len(data["channels"]) == 2          # saved in the new format
    again = NotificationSettings.from_dict(data)
    assert [c.to_dict() for c in again.channels] == [c.to_dict() for c in settings.channels]


@pytest.mark.parametrize("channel,expected", [
    (NotificationChannel("discord", "A", webhook_url="https://discord.com/api/webhooks/123/abc-DEF_1"), None),
    (NotificationChannel("discord", "A", webhook_url="https://discordapp.com/api/webhooks/123/abc"), None),
    (NotificationChannel("discord", "A", webhook_url="https://example.com/hook"), "webhook"),
    (NotificationChannel("discord", " ", webhook_url="https://discord.com/api/webhooks/1/a"), "nom"),
    (NotificationChannel("telegram", "T", bot_token=TOKEN, chat_id="123456"), None),
    (NotificationChannel("telegram", "T", bot_token=TOKEN, chat_id="-1001234567"), None),
    (NotificationChannel("telegram", "T", bot_token=TOKEN, chat_id="@moncanal"), None),
    (NotificationChannel("telegram", "T", bot_token="123:ABC", chat_id="1"), "token"),
    (NotificationChannel("telegram", "T", bot_token=TOKEN, chat_id="abc"), "chat_id"),
])
def test_channel_validation(channel, expected):
    problem = channel.problem()
    assert (problem is None) if expected is None else (expected in problem)


def test_destination_never_shows_secrets():
    d = NotificationChannel("discord", "A", webhook_url="https://discord.com/api/webhooks/1234567890/SECRETtoken")
    assert "SECRET" not in d.destination and "567890" in d.destination
    t = NotificationChannel("telegram", "T", bot_token=TOKEN, chat_id="42")
    assert TOKEN not in t.destination


def test_invalid_channel_type_rejected():
    with pytest.raises(config_mod.ConfigError, match="type"):
        NotificationSettings.from_dict({"channels": [{"type": "whatsapp"}]})


# ------------------------------------------------------------------ routing
class Recorder:
    def __init__(self, name, searches=()):
        self.name = name
        self.label = name
        self.searches = {s.casefold() for s in searches}
        self.got = []

    async def send(self, listing):
        self.got.append(listing.search_name)


async def test_dispatcher_routes_by_search():
    everything, ps5_only = Recorder("all"), Recorder("ps5", ["PS5"])
    d = Dispatcher([everything, ps5_only])
    d.start()
    for name in ("PS5", "Switch", "ps5"):
        d.submit(Listing(item_id=name, market="fr", title="t", url="u", search_name=name))
    await d.drain(5)
    await d.stop()
    assert everything.got == ["PS5", "Switch", "ps5"]
    assert ps5_only.got == ["PS5", "ps5"]


# ------------------------------------------------------------------ telegram detection & test send
async def test_telegram_detect_chats(fake_ebay):
    fake_ebay.telegram_updates = [update(111, type="private", first_name="Pierre"),
                                  update(-1002, type="supergroup", title="Bons plans")]
    username, chats, error = await telegram_detect_chats(TOKEN, api_root=fake_ebay.base_url)
    assert username == "EbayWatchTestBot" and error == ""
    assert chats[0] == ("-1002", "Bons plans (groupe)")              # most recent first
    assert ("111", "Pierre (conversation privée)") in chats

    fake_ebay.telegram_updates = []
    _, chats, error = await telegram_detect_chats(TOKEN, api_root=fake_ebay.base_url)
    assert chats == [] and error == ""

    _, _, error = await telegram_detect_chats("BAD:" + "x" * 30, api_root=fake_ebay.base_url)
    assert "token refusé" in error


async def test_send_test_on_each_kind(fake_ebay, monkeypatch):
    monkeypatch.setattr(notifiers_mod, "TELEGRAM_API_ROOT", fake_ebay.base_url)
    ok, msg = await send_test(NotificationChannel("discord", "Local", webhook_url=f"{fake_ebay.base_url}/discord/x"))
    assert ok and len(fake_ebay.discord_posts) == 1
    ok, msg = await send_test(NotificationChannel("telegram", "Tel", bot_token=TOKEN, chat_id="42"))
    assert ok and fake_ebay.telegram_posts[-1]["chat_id"] == "42"
    ok, msg = await send_test(NotificationChannel("discord", "Mort", webhook_url="http://127.0.0.1:9/nope"))
    assert not ok and "Mort" in msg


# ------------------------------------------------------------------ CLI
@pytest.fixture
def cfg(tmp_path, monkeypatch, fake_ebay):
    from rich.console import Console

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "console", Console(width=200, highlight=False))
    monkeypatch.setattr(notifiers_mod, "TELEGRAM_API_ROOT", fake_ebay.base_url)
    monkeypatch.setattr(config_mod, "DISCORD_WEBHOOK_RE", __import__("re").compile(r"^http://127\.0\.0\.1:\d+/discord/.+$"))
    path = tmp_path / "config.toml"
    cli.main(["-f", str(path), "init"])
    return path


def test_cli_add_discord_telegram_and_search(cfg, fake_ebay, capsys):
    assert cli.main(["-f", str(cfg), "add-discord", f"{fake_ebay.base_url}/discord/abc", "--name", "Serveur"]) == 0
    assert len(fake_ebay.discord_posts) == 1                          # tested before saving

    assert cli.main(["-f", str(cfg), "add-telegram", TOKEN]) == 2      # nobody wrote to the bot yet
    assert "@EbayWatchTestBot" in capsys.readouterr().out
    fake_ebay.telegram_updates = [update(777, type="private", first_name="Pierre")]
    assert cli.main(["-f", str(cfg), "add-telegram", TOKEN, "--searches", "Switch OLED"]) == 0

    assert cli.main(["-f", str(cfg), "add-search", "lego 42143", "-c", "fr", "de", "--max-price", "350"]) == 0
    saved = Config.load(cfg)
    assert [(c.kind, c.name, c.chat_id, c.searches) for c in saved.notifications.channels] == [
        ("discord", "Serveur", "", []), ("telegram", "Telegram", "777", ["Switch OLED"])]
    lego = saved.get_search("lego 42143")
    assert lego.countries == ["fr", "de"] and lego.max_price == 350
    assert cli.main(["-f", str(cfg), "add-discord", "https://example.com/x"]) == 1   # invalid URL refused


# ------------------------------------------------------------------ interface
def make_app(tmp_path, fake_ebay, monkeypatch):
    monkeypatch.setattr(notifiers_mod, "TELEGRAM_API_ROOT", fake_ebay.base_url)
    monkeypatch.setattr(config_mod, "DISCORD_WEBHOOK_RE", __import__("re").compile(r"^http://127\.0\.0\.1:\d+/discord/.+$"))
    path = tmp_path / "config.toml"
    path.write_text(template_text(), encoding="utf-8")
    sources = []

    def factory(cfg):
        sources.append(FakeSource())
        return sources[-1]

    return EbayWatchApp(Config.load(path), autostart=False, source_factory=factory), path, sources


async def test_quick_add_keywords_from_interface(tmp_path, fake_ebay, monkeypatch):
    app, path, sources = make_app(tmp_path, fake_ebay, monkeypatch)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.press("2")
        await settle(pilot)
        app.query_one("#qa-keywords", Input).focus()
        await pilot.press(*"ps5 slim")                               # typed for real (letters aren't shortcuts here)
        app.query_one("#qa-countries", Input).value = "fr uk"
        app.query_one("#qa-max", Input).value = "400"
        app.query_one("#qa-keywords", Input).focus()
        await pilot.press("enter")
        await settle(pilot, 4)
        assert app.query_one("#qa-keywords", Input).value == ""         # ready for the next one
        assert app.runtime is not None                                  # monitoring started automatically
        table = app.query_one("#search-table", DataTable)
        assert any("ps5 slim" in str(table.get_row_at(i)[2]) for i in range(table.row_count))

        app.query_one("#qa-keywords", Input).value = "PS5  Slim"        # same keywords again -> reused, no duplicate
        app.query_one("#qa-countries", Input).value = "de"
        await pilot.click("#qa-add")
        await settle(pilot, 4)
        await pilot.press("q")
        await settle(pilot)
    saved = Config.load(path)
    matching = [s for s in saved.searches if s.keywords.casefold() == "ps5 slim"]
    assert len(matching) == 1                                          # template had "PS5 Slim" (disabled)
    reused = matching[0]
    assert reused.enabled is True and reused.countries == ["fr", "uk", "de"] and reused.max_price == 400


async def test_quick_add_new_keywords(tmp_path, fake_ebay, monkeypatch):
    app, path, _ = make_app(tmp_path, fake_ebay, monkeypatch)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.press("2")
        await settle(pilot)
        app.query_one("#qa-keywords", Input).value = "lego 42143"
        app.query_one("#qa-countries", Input).value = "it, es"
        await pilot.click("#qa-add")
        await settle(pilot, 4)
        app.query_one("#qa-countries", Input).value = "zz"             # invalid country -> clear error, nothing saved
        app.query_one("#qa-keywords", Input).value = "rtx 4090"
        await pilot.click("#qa-add")
        await settle(pilot, 3)
        await pilot.press("q")
        await settle(pilot)
    saved = Config.load(path)
    lego = saved.get_search("lego 42143")
    assert lego is not None and lego.countries == ["it", "es"] and lego.enabled
    assert saved.get_search("rtx 4090") is None


async def test_add_discord_and_telegram_from_notifications_tab(tmp_path, fake_ebay, monkeypatch):
    app, path, _ = make_app(tmp_path, fake_ebay, monkeypatch)
    fake_ebay.telegram_updates = [update(424242, type="private", first_name="Pierre")]
    async with app.run_test(size=(180, 60)) as pilot:
        await pilot.press("3")
        await settle(pilot)
        await pilot.click("#ch-add-discord")
        await settle(pilot, 3)
        form = app.screen
        assert isinstance(form, ChannelFormScreen) and form.kind == "discord"
        form.query_one("#c-url", Input).value = "https://example.com/not-a-webhook"
        await pilot.press("ctrl+s")
        await settle(pilot)
        assert "webhook" in str(form.query_one("#channel-status", Static).render()).lower()   # refused
        form.query_one("#c-url", Input).value = f"{fake_ebay.base_url}/discord/abc"
        form.query_one("#c-name", Input).value = "Mon serveur"
        form.query_one("#c-searches", SelectionList).select("Switch OLED")
        form.query_one("#test", Button).press()
        for _ in range(30):
            await settle(pilot)
            if fake_ebay.discord_posts:
                break
        assert len(fake_ebay.discord_posts) == 1                     # real test message received
        assert "envoyé" in str(form.query_one("#channel-status", Static).render())
        await pilot.press("ctrl+s")
        await settle(pilot, 3)
        assert not isinstance(app.screen, ChannelFormScreen)

        await pilot.click("#ch-add-telegram")
        await settle(pilot, 3)
        form = app.screen
        form.query_one("#c-token", Input).value = TOKEN
        form.query_one("#detect", Button).press()
        for _ in range(30):
            await settle(pilot)
            if form.query_one("#c-chat", Input).value:
                break
        assert form.query_one("#c-chat", Input).value == "424242"   # detected automatically
        await pilot.press("ctrl+s")
        await settle(pilot, 3)
        assert not isinstance(app.screen, ChannelFormScreen)

        status = str(app.query_one("#status", Static).render())
        assert "Discord ✓" in status and "Telegram ✓" in status
        table = app.query_one("#channel-table", DataTable)
        assert table.row_count == 2

        table.focus()
        table.move_cursor(row=1)
        await pilot.click("#ch-toggle")                                # disable telegram
        await settle(pilot, 3)
        assert "Telegram ✗" in str(app.query_one("#status", Static).render())

        table.move_cursor(row=0)
        await pilot.click("#ch-test")
        for _ in range(30):
            await settle(pilot)
            if len(fake_ebay.discord_posts) >= 2:
                break
        assert len(fake_ebay.discord_posts) == 2
    saved = Config.load(path)
    discord, telegram = saved.notifications.channels
    assert discord.name == "Mon serveur" and discord.searches == ["Switch OLED"]
    assert telegram.chat_id == "424242" and telegram.enabled is False


async def test_delete_channel(tmp_path, fake_ebay, monkeypatch):
    app, path, _ = make_app(tmp_path, fake_ebay, monkeypatch)
    app.config.notifications.channels.append(
        NotificationChannel("discord", "A supprimer", webhook_url=f"{fake_ebay.base_url}/discord/x"))
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.press("3")
        await settle(pilot)
        app._refresh_channels()
        await pilot.click("#ch-delete")
        await settle(pilot, 3)
        await pilot.press("y")
        await settle(pilot, 3)
    assert Config.load(path).notifications.channels == []
