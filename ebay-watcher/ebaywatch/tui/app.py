"""Terminal user interface (Textual)."""

from __future__ import annotations

import webbrowser
from collections import deque
import time
from datetime import datetime, timezone
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.message import Message
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Footer, Header, Input, RichLog, Static, TabbedContent, TabPane

from ..config import Config, ConfigError, Search
from ..engine import Event, ExistingListings, LogEvent, NewListing, Target, TargetState, TargetUpdated
from ..markets import get_market
from ..models import Listing
from ..notifiers import build_notifiers
from ..runtime import Runtime, build_runtime
from ..store import Store
from .screens import ApiSetupScreen, ChannelFormScreen, ConfirmScreen, SearchFormScreen, SettingsScreen

FEED_LIMIT = 500


def _detection_delay(listing: Listing) -> str:
    """Time between publication on eBay and detection by the bot (API listings only)."""
    if listing.preexisting or listing.created_at is None:
        return "—"
    seconds = max(0, int((listing.found_at - listing.created_at).total_seconds()))
    return f"détectée {seconds // 60} min {seconds % 60:02d} s après publication"


def relative_age(moment: datetime | None) -> str:
    if moment is None:
        return "—"
    seconds = (datetime.now(timezone.utc) - moment).total_seconds()
    if seconds < 60:
        return "< 1 min"
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h {int(seconds % 3600 // 60):02d}"
    return moment.astimezone().strftime("%d/%m")

_STATE_STYLE = {
    TargetState.PENDING: "dim",
    TargetState.CHECKING: "cyan",
    TargetState.OK: "green",
    TargetState.BASELINE: "blue",
    TargetState.ERROR: "yellow",
    TargetState.BLOCKED: "bold red",
}
_BUYING_LABEL = {"all": "Tous", "bin": "Achat imm.", "auction": "Enchères"}


class EngineMessage(Message):
    def __init__(self, event: Event) -> None:
        super().__init__()
        self.event = event


class EbayWatchApp(App[None]):
    TITLE = "eBay Watcher"
    SUB_TITLE = "nouvelles annonces en temps réel"
    CSS_PATH = "app.tcss"

    BINDINGS = [
        Binding("s", "toggle_engine", "Marche/Arrêt"),
        Binding("a", "add_search", "Ajouter"),
        Binding("e", "edit_search", "Modifier"),
        Binding("d", "delete_search", "Suppr."),
        Binding("t", "toggle_search", "Activer"),
        Binding("o", "open_listing", "Ouvrir"),
        Binding("p", "settings", "Réglages"),
        Binding("k", "api_setup", "Clés API"),
        Binding("r", "reload", "Recharger", show=False),
        Binding("n", "test_notifications", "Tester notifs", show=False),
        Binding("1", "show_tab('feed')", "Annonces", show=False),
        Binding("2", "show_tab('searches')", "Recherches", show=False),
        Binding("3", "show_tab('notifications')", "Notifications", show=False),
        Binding("4", "show_tab('log')", "Journal", show=False),
        Binding("q", "quit", "Quitter"),
    ]

    def __init__(self, config: Config, autostart: bool = True, store: Store | None = None,
                 source_factory=None) -> None:
        super().__init__()
        self.config = config
        self.autostart = autostart
        self.store = store or Store(config.database_path)
        self.source_factory = source_factory      # tests can inject a fake source
        self.runtime: Runtime | None = None
        self.feed: deque[Listing] = deque(maxlen=FEED_LIMIT)
        self.targets: dict[tuple[str, str], Target] = {}
        self.session_new = 0
        self._block_hint_shown = False

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("", id="status")
        with TabbedContent(initial="feed"):
            with TabPane("① Annonces", id="feed"):
                with Horizontal(id="feed-split"):
                    yield DataTable(id="feed-table", cursor_type="row", zebra_stripes=True)
                    yield Static(id="detail", markup=False)
            with TabPane("② Recherches", id="searches"):
                with Horizontal(id="quick-add"):
                    yield Input(placeholder="➕ Nouveaux mots-clés (ex : nintendo switch oled) puis Entrée",
                                id="qa-keywords")
                    yield Input(value=self._default_countries(), placeholder="pays : fr uk de",
                                id="qa-countries")
                    yield Input(placeholder="prix max €", id="qa-max", restrict=r"[0-9.,]*")
                    yield Button("Ajouter", id="qa-add", variant="success")
                yield DataTable(id="search-table", cursor_type="row", zebra_stripes=True)
                yield Static(
                    "Entrée : modifier   A : ajouter (toutes les options)   D : supprimer   T : activer/désactiver"
                    "   — config.toml est mis à jour automatiquement",
                    classes="hint",
                )
            with TabPane("③ Notifications", id="notifications"):
                with Horizontal(classes="toolbar"):
                    yield Button("+ Discord", id="ch-add-discord", variant="primary")
                    yield Button("+ Telegram", id="ch-add-telegram", variant="primary")
                    yield Button("Modifier", id="ch-edit")
                    yield Button("Tester", id="ch-test")
                    yield Button("Activer / désactiver", id="ch-toggle")
                    yield Button("Supprimer", id="ch-delete", variant="error")
                yield DataTable(id="channel-table", cursor_type="row", zebra_stripes=True)
                yield Static("Chaque nouvelle annonce est envoyée sur tous les canaux actifs (ou seulement pour les "
                             "recherches choisies). Plusieurs Discord / Telegram possibles.", classes="hint")
            with TabPane("④ Journal", id="log"):
                yield RichLog(id="log-view", wrap=True, highlight=False, markup=False, max_lines=2000)
        yield DataTable(id="target-table", cursor_type="none", zebra_stripes=False)
        yield Footer()

    def on_mount(self) -> None:
        feed = self.query_one("#feed-table", DataTable)
        feed.add_column("Publiée", width=9, key="age")
        feed.add_column("Pays", width=4, key="country")
        feed.add_column("Recherche", width=14, key="search")
        feed.add_column("Titre", width=48, key="title")
        feed.add_column("Prix", width=12, key="price")
        feed.add_column("Type", width=8, key="type")

        searches = self.query_one("#search-table", DataTable)
        for label, width in (("Active", 6), ("Nom", 20), ("Mots-clés", 28), ("Pays", 16), ("Prix", 16),
                             ("Format", 11), ("État", 9), ("Exclus", 30)):
            searches.add_column(label, width=width)

        channels = self.query_one("#channel-table", DataTable)
        for label, width in (("Actif", 6), ("Type", 9), ("Nom", 22), ("Destination", 26), ("Recherches", 30),
                             ("Dernier test", 40)):
            channels.add_column(label, width=width)
        self._channel_results: dict[str, str] = {}
        self._refresh_channels()

        targets = self.query_one("#target-table", DataTable)
        for label, width in (("Cible", 26), ("État", 13), ("Dernier contrôle", 16), ("Prochain", 9),
                             ("Annonces", 8), ("Nouvelles", 9), ("Détail", 60)):
            targets.add_column(label, width=width)

        for listing in self.store.recent_listings(FEED_LIMIT):
            self.feed.append(listing)
        self._refresh_feed()
        self._refresh_searches()
        self._rebuild_targets()
        self.set_interval(1.0, self._tick)
        self.set_interval(20.0, self._refresh_feed)          # keeps "il y a X min" up to date
        self._log("info", f"Configuration : {self.config.path or '(mémoire)'}")
        if self.autostart and any(s.enabled for s in self.config.searches):
            self.call_after_refresh(self.action_toggle_engine)
        elif not self.config.searches:
            self._log("info", "Aucune recherche : appuie sur A pour en ajouter une.")
        self._refresh_status()

    _MAIN_SCREEN_ONLY = {
        "toggle_engine", "add_search", "edit_search", "delete_search", "toggle_search", "open_listing",
        "settings", "reload", "test_notifications", "show_tab", "quit", "api_setup",
    }

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # Ignore main-screen shortcuts while a dialog is open.
        if action in self._MAIN_SCREEN_ONLY and len(self.screen_stack) > 1:
            return False
        return True

    # --------------------------------------------------------------- helpers
    def _log(self, level: str, message: str) -> None:
        style = {"warning": "yellow", "error": "bold red"}.get(level, "")
        stamp = datetime.now().strftime("%H:%M:%S")
        self.query_one("#log-view", RichLog).write(Text(f"{stamp}  {message}", style=style))

    def _refresh_status(self) -> None:
        running = self.runtime is not None and self.runtime.engine.running
        engine = self.runtime.engine if self.runtime else None
        n = self.config.notifications
        parts = [
            Text("● EN COURS" if running else "■ ARRÊTÉ", style="bold green" if running else "bold red"),
            Text(f"   {sum(1 for s in self.config.searches if s.enabled)}/{len(self.config.searches)} recherches"),
            Text(f"   {len(self.targets)} cibles"),
            Text(f"   {engine.requests if engine else 0} requêtes"),
            Text(f"   {self.session_new} nouvelles", style="bold"),
            Text("   source : API officielle" if self.config.effective_backend == "api" else "   source : pages eBay",
                 style="green" if self.config.effective_backend == "api" else ""),
            Text(f"   toutes les {int(engine.interval) if engine else self.config.general.interval_seconds} s"),
            *self._quota_parts(),
            *self._channel_parts(n),
        ]
        self.query_one("#status", Static).update(Text.assemble(*parts))

    @staticmethod
    def _channel_parts(n) -> list[Text]:
        parts = []
        for kind, label in (("discord", "Discord"), ("telegram", "Telegram")):
            count = len(n.active(kind))
            text = f"   {label} ✓" + (f"×{count}" if count > 1 else "") if count else f"   {label} ✗"
            parts.append(Text(text, style="green" if count else "dim"))
        return parts

    def _quota_parts(self) -> list[Text]:
        if self.config.effective_backend != "api":
            return []
        used = self.store.api_calls_today()
        limit = self.config.general.api_daily_limit
        ratio = used / limit if limit else 0
        style = "bold red" if ratio >= 0.95 else "yellow" if ratio >= 0.8 else "dim"
        return [Text(f"   API {used}/{limit}", style=style)]

    def _tick(self) -> None:
        self._refresh_status()
        self._refresh_targets()

    def _refresh_feed(self) -> None:
        table = self.query_one("#feed-table", DataTable)
        cursor = table.cursor_row
        table.clear()
        for index, listing in enumerate(reversed(self.feed)):
            dim = "dim" if listing.preexisting else ""
            kind = Text("Enchère", style=f"magenta {dim}") if listing.is_auction else Text("Achat", style=dim)
            age = (Text("déjà là", style="dim italic") if listing.preexisting and listing.created_at is None
                   else Text(relative_age(listing.created_at or listing.found_at), style=dim or "cyan"))
            table.add_row(
                age,
                Text(listing.market.upper(), style=dim),
                Text(listing.search_name, style=dim),
                Text(listing.title, style=dim),
                Text(listing.display_price, style=f"bold {dim}".strip()),
                kind,
                key=str(index),
            )
        if table.row_count:
            table.move_cursor(row=min(cursor, table.row_count - 1))
        self._refresh_detail()

    def _refresh_detail(self) -> None:
        panel = self.query_one("#detail", Static)
        listing = self._listing_under_cursor()
        if listing is None:
            panel.update(Text.assemble(
                ("Aucune annonce pour l'instant.\n\n", "bold"),
                ("Au démarrage, les annonces déjà en ligne s'affichent en gris (aperçu, sans alerte). "
                 "Ensuite, chaque nouvelle annonce apparaît en haut, en clair, avec une alerte.\n\n", ""),
                ("Les cibles et leur état sont visibles en bas de l'écran.", "dim"),
            ))
            return
        market = get_market(listing.market)
        rows: list[tuple[str, str]] = [
            ("Prix", listing.display_price),
            ("Livraison", listing.shipping_text or "—"),
            ("Type", ("Enchère" + (f" · {listing.bids} enchère(s)" if listing.bids is not None else ""))
                     if listing.is_auction else "Achat immédiat"),
            ("État", listing.subtitle or "—"),
            ("Lieu", listing.location_text or "—"),
            ("Site", f"eBay {market.name}"),
            ("Recherche", listing.search_name),
            ("Publiée", relative_age(listing.created_at) if listing.created_at else "—"),
            ("Délai", _detection_delay(listing)),
            ("Détectée", "au lancement (aperçu)" if listing.preexisting
             else listing.found_at.astimezone().strftime("%d/%m %H:%M:%S")),
        ]
        parts: list[tuple[str, str] | str] = [(listing.title + "\n\n", "bold")]
        for label, value in rows:
            parts.append((f"{label:<10}", "dim"))
            parts.append((value + "\n", "bold" if label == "Prix" else ""))
        if listing.preexisting:
            parts.append(("\nDéjà en ligne au lancement : affichée pour aperçu, pas d'alerte.\n", "italic yellow"))
        parts.append(("\n" + listing.url + "\n", "underline cyan"))
        parts.append(("\nEntrée / O : ouvrir dans le navigateur", "dim"))
        panel.update(Text.assemble(*parts))

    def _refresh_searches(self) -> None:
        table = self.query_one("#search-table", DataTable)
        cursor = table.cursor_row
        table.clear()
        for s in self.config.searches:
            if s.min_price is not None or s.max_price is not None:
                low = f"{s.min_price:g}" if s.min_price is not None else "0"
                high = f"{s.max_price:g}" if s.max_price is not None else "∞"
                price = f"{low}–{high} {s.currency}"
            else:
                price = "—"
            table.add_row(
                Text("✔", style="green") if s.enabled else Text("✘", style="red"),
                Text(s.name),
                Text(s.keywords),
                " ".join(c.upper() for c in s.countries),
                price,
                _BUYING_LABEL[s.buying_format.value],
                {"all": "Tous", "new": "Neuf", "used": "Occasion"}[s.condition.value],
                Text(", ".join(s.exclude)),
                key=s.key,
            )
        if table.row_count:
            table.move_cursor(row=min(cursor, table.row_count - 1))

    def _rebuild_targets(self) -> None:
        if self.runtime is not None:
            self.targets = {(t.search.key, t.market.code): t for t in self.runtime.engine.targets}
        else:
            self.targets = {
                (s.key, code): Target(search=s, market=get_market(code))
                for s in self.config.searches if s.enabled for code in s.countries
            }
        self._refresh_targets()

    def _refresh_targets(self) -> None:
        table = self.query_one("#target-table", DataTable)
        table.clear()
        running = self.runtime is not None and self.runtime.engine.running
        now = time.monotonic()
        for target in self.targets.values():
            last = target.last_check.astimezone().strftime("%H:%M:%S") if target.last_check else "—"
            if not running:
                upcoming = "—"
            elif target.state is TargetState.CHECKING:
                upcoming = "en cours"
            else:
                upcoming = f"{max(0, int(target.next_run - now))} s"
            table.add_row(
                Text(target.label),
                Text(target.state.value, style=_STATE_STYLE[target.state]),
                last,
                upcoming,
                str(target.last_count),
                str(target.new_total),
                Text(target.message),
            )

    def _selected_search(self) -> Search | None:
        table = self.query_one("#search-table", DataTable)
        if not self.config.searches or table.row_count == 0:
            return None
        row = max(0, min(table.cursor_row, len(self.config.searches) - 1))
        return self.config.searches[row]

    def _save_config(self) -> bool:
        try:
            if self.config.path is not None:
                self.config.save()
            return True
        except (ConfigError, OSError) as exc:
            self.notify(f"Sauvegarde impossible : {exc}", severity="error", markup=False)
            return False

    # ---------------------------------------------------------------- engine
    def _on_engine_event(self, event: Event) -> None:
        self.post_message(EngineMessage(event))

    @on(EngineMessage)
    def _handle_engine_message(self, message: EngineMessage) -> None:
        event = message.event
        if isinstance(event, NewListing):
            self.session_new += 1
            self.feed.append(event.listing)
            self._refresh_feed()
            listing = event.listing
            self.notify(f"{listing.title}\n{listing.display_price}", title=f"🆕 {listing.search_name}",
                        timeout=8, markup=False)
            if self.config.notifications.sound:
                self.bell()
        elif isinstance(event, ExistingListings):
            known = {(l.search_name, l.item_id) for l in self.feed}
            fresh = [l for l in reversed(event.listings) if (l.search_name, l.item_id) not in known]
            self.feed.extend(fresh)
            if fresh:
                self._refresh_feed()
                self._log("info", f"{event.target.label} : {len(fresh)} annonce(s) déjà en ligne affichée(s) "
                                  "en gris (aperçu, pas d'alerte)")
        elif isinstance(event, TargetUpdated):
            self._refresh_targets()
            if (event.target.state is TargetState.BLOCKED and self.config.effective_backend == "html"
                    and not self._block_hint_shown):
                self._block_hint_shown = True
                message = ("eBay bloque la lecture de ses pages depuis ta connexion (403).\n"
                           "Solution fiable : l'API officielle eBay, gratuite. Appuie sur K pour la configurer.")
                self.notify(message, title="eBay bloque les requêtes", severity="error", timeout=60, markup=False)
                self._log("error", message.replace("\n", " "))
        elif isinstance(event, LogEvent):
            self._log(event.level, event.message)

    async def _start_engine(self) -> None:
        if self.runtime is not None:
            return
        try:
            source = self.source_factory(self.config) if self.source_factory else None
            self.runtime = build_runtime(
                self.config,
                on_event=self._on_engine_event,
                on_notify_error=lambda msg: self.post_message(EngineMessage(LogEvent("warning", msg))),
                store=self.store,
                source=source,
            )
        except (ValueError, ConfigError) as exc:
            self.notify(str(exc), severity="error", markup=False)
            self._log("error", str(exc))
            self.runtime = None
            return
        self._rebuild_targets()
        await self.runtime.engine.start()
        self._refresh_status()

    async def _stop_engine(self) -> None:
        runtime, self.runtime = self.runtime, None
        if runtime is not None:
            await runtime.aclose()
        self._rebuild_targets()
        self._refresh_status()

    async def _restart_if_running(self) -> None:
        was_running = self.runtime is not None
        await self._stop_engine()
        if was_running:
            await self._start_engine()

    # ---------------------------------------------------------------- actions
    async def action_toggle_engine(self) -> None:
        if self.runtime is None:
            if not any(s.enabled for s in self.config.searches):
                self.notify("Aucune recherche active (onglet ② Recherches, touche A ou T).", severity="warning")
                return
            await self._start_engine()
        else:
            await self._stop_engine()

    def action_show_tab(self, tab: str) -> None:
        self.query_one(TabbedContent).active = tab

    @work(exclusive=True, group="dialog")
    async def action_add_search(self) -> None:
        result = await self.push_screen_wait(SearchFormScreen(None, {s.key for s in self.config.searches}))
        if result is None:
            return
        self.config.searches.append(result)
        if self._save_config():
            self.notify(f"Recherche « {result.name} » ajoutée", markup=False)
        self._refresh_searches()
        await self._restart_if_running()

    @work(exclusive=True, group="dialog")
    async def action_edit_search(self) -> None:
        search = self._selected_search()
        if search is None:
            self.notify("Sélectionne une recherche dans l'onglet ② Recherches", severity="warning")
            self.action_show_tab("searches")
            return
        result = await self.push_screen_wait(SearchFormScreen(search, {s.key for s in self.config.searches}))
        if result is None:
            return
        index = self.config.searches.index(search)
        self.config.searches[index] = result
        if result.key != search.key or result.keywords != search.keywords or result.countries != search.countries:
            # Different query: start from a fresh baseline to avoid a burst of old listings.
            self.store.reset_search(result.key)
        self._save_config()
        self._refresh_searches()
        await self._restart_if_running()

    @work(exclusive=True, group="dialog")
    async def action_delete_search(self) -> None:
        search = self._selected_search()
        if search is None:
            return
        if not await self.push_screen_wait(ConfirmScreen(f"Supprimer la recherche « {search.name} » ?")):
            return
        self.config.searches.remove(search)
        self.store.reset_search(search.key)
        self._save_config()
        self._refresh_searches()
        await self._restart_if_running()

    async def action_toggle_search(self) -> None:
        search = self._selected_search()
        if search is None:
            return
        search.enabled = not search.enabled
        self._save_config()
        self._refresh_searches()
        await self._restart_if_running()

    @work(exclusive=True, group="dialog")
    async def action_settings(self) -> None:
        data = await self.push_screen_wait(SettingsScreen(self.config))
        if data is None:
            return
        path = self.config.path
        self.config = Config.from_dict(data, path)
        self._save_config()
        self._refresh_channels()
        self.notify("Paramètres enregistrés")
        await self._restart_if_running()
        self._refresh_status()

    @work(exclusive=True, group="dialog")
    async def action_api_setup(self) -> None:
        data = await self.push_screen_wait(ApiSetupScreen(self.config))
        if data is None:
            return
        self.config = Config.from_dict(data, self.config.path)
        self._save_config()
        self._block_hint_shown = False
        self.notify("Clés API enregistrées : le bot utilise maintenant l'API officielle eBay.")
        await self._restart_if_running()
        if self.runtime is None and any(s.enabled for s in self.config.searches):
            await self._start_engine()
        self._refresh_status()

    # ------------------------------------------------------------ quick add
    def _default_countries(self) -> str:
        last = self.config.searches[-1].countries if self.config.searches else ["fr"]
        return " ".join(last)

    def _unique_search_name(self, base: str) -> str:
        taken = {s.key for s in self.config.searches}
        name, n = base, 2
        while name.strip().casefold() in taken:
            name, n = f"{base} {n}", n + 1
        return name

    @on(Input.Submitted, "#qa-keywords, #qa-countries, #qa-max")
    @on(Button.Pressed, "#qa-add")
    async def _quick_add(self) -> None:
        keywords_input = self.query_one("#qa-keywords", Input)
        keywords = keywords_input.value.strip()
        if not keywords:
            self.notify("Tape d'abord des mots-clés.", severity="warning")
            keywords_input.focus()
            return
        countries = self.query_one("#qa-countries", Input).value.replace(",", " ").split() or ["fr"]
        max_raw = self.query_one("#qa-max", Input).value.strip().replace(",", ".")
        try:
            search = Search.from_dict({
                "name": self._unique_search_name(keywords),
                "keywords": keywords,
                "countries": countries,
                "max_price": float(max_raw) if max_raw else None,
            })
        except (ConfigError, ValueError) as exc:
            self.notify(str(exc), severity="error", markup=False)
            return
        same = next((s for s in self.config.searches
                     if " ".join(s.keywords.casefold().split()) == " ".join(keywords.casefold().split())), None)
        if same is not None:
            # Already watched: reuse it (re-enable, add the new countries, update the max price).
            added = [c for c in search.countries if c not in same.countries]
            same.countries.extend(added)
            same.enabled = True
            if search.max_price is not None:
                same.max_price = search.max_price
            search = same
            message = (f"« {same.name} » était déjà surveillée : réactivée" +
                       (f", pays ajoutés : {', '.join(c.upper() for c in added)}" if added else ""))
        else:
            self.config.searches.append(search)
            where = ", ".join(c.upper() for c in search.countries)
            message = f"« {search.name} » ajoutée ({where}) : surveillance en cours"
        self._save_config()
        self._refresh_searches()
        keywords_input.value = ""
        self.query_one("#qa-max", Input).value = ""
        keywords_input.focus()
        self.notify(message, markup=False)
        self._log("info", message)
        if self.runtime is not None:
            await self._restart_if_running()
        else:
            await self._start_engine()
        self._refresh_status()

    # ------------------------------------------------------------ notification channels
    def _refresh_channels(self) -> None:
        table = self.query_one("#channel-table", DataTable)
        cursor = table.cursor_row
        table.clear()
        for channel in self.config.notifications.channels:
            active = channel.enabled and channel.complete
            table.add_row(
                Text("✔", style="green") if active else Text("✘", style="red"),
                "Discord" if channel.kind == "discord" else "Telegram",
                Text(channel.name),
                Text(channel.destination, style="dim"),
                Text(", ".join(channel.searches) if channel.searches else "toutes"),
                Text(self._channel_results.get(channel.name, "—")),
            )
        if not self.config.notifications.channels:
            table.add_row("", "", Text("Aucun canal : clique « + Discord » ou « + Telegram »", style="italic"),
                          "", "", "")
        elif table.row_count:
            table.move_cursor(row=min(cursor, table.row_count - 1))

    def _selected_channel(self):
        channels = self.config.notifications.channels
        if not channels:
            self.notify("Aucun canal : ajoute d'abord un Discord ou un Telegram.", severity="warning")
            return None
        row = self.query_one("#channel-table", DataTable).cursor_row
        return channels[max(0, min(row, len(channels) - 1))]

    async def _channels_changed(self) -> None:
        self._save_config()
        self._refresh_channels()
        self._refresh_status()
        await self._restart_if_running()

    @work(exclusive=True, group="dialog")
    async def _open_channel_form(self, kind: str, channel=None) -> None:
        names = {c.name for c in self.config.notifications.channels}
        result = await self.push_screen_wait(
            ChannelFormScreen(kind, channel, [s.name for s in self.config.searches], names))
        if result is None:
            return
        channels = self.config.notifications.channels
        if channel is not None and channel in channels:
            channels[channels.index(channel)] = result
        else:
            channels.append(result)
        self.notify(f"{result.kind.capitalize()} « {result.name} » enregistré", markup=False)
        await self._channels_changed()

    @on(Button.Pressed, "#ch-add-discord")
    def _add_discord(self) -> None:
        self._open_channel_form("discord")

    @on(Button.Pressed, "#ch-add-telegram")
    def _add_telegram(self) -> None:
        self._open_channel_form("telegram")

    @on(Button.Pressed, "#ch-edit")
    @on(DataTable.RowSelected, "#channel-table")
    def _edit_channel(self) -> None:
        channel = self._selected_channel()
        if channel is not None:
            self._open_channel_form(channel.kind, channel)

    @on(Button.Pressed, "#ch-toggle")
    async def _toggle_channel(self) -> None:
        channel = self._selected_channel()
        if channel is not None:
            channel.enabled = not channel.enabled
            await self._channels_changed()

    @on(Button.Pressed, "#ch-delete")
    @work(exclusive=True, group="dialog")
    async def _delete_channel(self) -> None:
        channel = self._selected_channel()
        if channel is None:
            return
        if await self.push_screen_wait(ConfirmScreen(f"Supprimer le canal « {channel.name} » ?")):
            self.config.notifications.channels.remove(channel)
            await self._channels_changed()

    @on(Button.Pressed, "#ch-test")
    @work(exclusive=True, group="notif-test")
    async def _test_channel(self) -> None:
        from ..notifiers import send_test

        channel = self._selected_channel()
        if channel is None:
            return
        self._channel_results[channel.name] = "envoi…"
        self._refresh_channels()
        ok, message = await send_test(channel)
        stamp = datetime.now().strftime("%H:%M")
        self._channel_results[channel.name] = f"{'✔' if ok else '✘'} {stamp} {message if not ok else 'reçu ?'}"
        self._refresh_channels()
        self.notify(message, severity="information" if ok else "error", markup=False)

    async def action_reload(self) -> None:
        if self.config.path is None:
            return
        try:
            new_config = Config.load(self.config.path)
        except ConfigError as exc:
            self.notify(str(exc), severity="error", timeout=10, markup=False)
            self._log("error", str(exc))
            return
        self.config = new_config
        self._refresh_searches()
        self._refresh_channels()
        await self._restart_if_running()
        self._rebuild_targets()
        self.notify("Configuration rechargée depuis le fichier")

    def _listing_under_cursor(self) -> Listing | None:
        table = self.query_one("#feed-table", DataTable)
        if not self.feed or table.row_count == 0:
            return None
        items = list(reversed(self.feed))
        return items[max(0, min(table.cursor_row, len(items) - 1))]

    def action_open_listing(self) -> None:
        listing = self._listing_under_cursor()
        if listing is None:
            return
        try:
            webbrowser.open(listing.url, new=2)
        except Exception:  # noqa: BLE001 - fall back to Textual (works over SSH too)
            self.open_url(listing.url)

    @on(DataTable.RowHighlighted, "#feed-table")
    def _feed_row_highlighted(self) -> None:
        self._refresh_detail()

    @on(DataTable.RowSelected, "#feed-table")
    def _feed_row_selected(self) -> None:
        self.action_open_listing()

    @on(DataTable.RowSelected, "#search-table")
    def _search_row_selected(self) -> None:
        self.action_edit_search()

    @work(exclusive=True, group="notif-test")
    async def action_test_notifications(self) -> None:
        from ..notifiers import send_test

        channels = self.config.notifications.active()
        if not channels:
            self.notify("Aucun canal actif : onglet ③ Notifications (touche 3).", severity="warning")
            self.action_show_tab("notifications")
            return
        for channel in channels:
            ok, message = await send_test(channel)
            self._channel_results[channel.name] = f"{'✔' if ok else '✘'} {datetime.now():%H:%M} " + (
                "reçu ?" if ok else message)
            self.notify(message, severity="information" if ok else "error", markup=False)
        self._refresh_channels()

    async def action_quit(self) -> None:
        await self._stop_engine()
        self.store.close()
        self.exit()


def run_tui(config_path: Path, autostart: bool = True) -> None:
    config = Config.load(config_path)
    EbayWatchApp(config, autostart=autostart).run()
