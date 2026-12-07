"""Modal screens: search form, settings, confirmation."""

from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.containers import Grid, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Select, SelectionList, Static, Switch
from textual.widgets.selection_list import Selection

from ..config import DEFAULT_RATES_TO_EUR, Config, ConfigError, Search
from ..markets import MARKETS

BUYING_OPTIONS = [("Tous formats", "all"), ("Achat immédiat", "bin"), ("Enchères", "auction")]
CONDITION_OPTIONS = [("Tous états", "all"), ("Neuf", "new"), ("Occasion", "used")]
CURRENCY_OPTIONS = [(c, c) for c in DEFAULT_RATES_TO_EUR]
TITLE_MATCH_OPTIONS = [
    ("Réglage global (par défaut)", "default"),
    ("Tous les mots dans le titre", "all"),
    ("Au moins un mot dans le titre", "any"),
    ("Pas de filtre titre (eBay seul)", "off"),
]


def _fmt_number(value: float | None) -> str:
    if value is None:
        return ""
    return str(int(value)) if float(value).is_integer() else str(value)


def _parse_optional_number(raw: str, label: str) -> float | None:
    raw = raw.strip().replace(",", ".").replace(" ", "")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{label} : « {raw} » n'est pas un nombre") from None


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [("escape", "dismiss(False)", "Annuler"), ("y", "dismiss(True)", "Oui"), ("o", "dismiss(True)", "Oui")]

    def __init__(self, question: str) -> None:
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Grid(id="confirm-dialog", classes="dialog"):
            yield Label(self.question, id="confirm-question")
            yield Button("Oui", variant="error", id="yes")
            yield Button("Non", variant="primary", id="no")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class SearchFormScreen(ModalScreen[Search | None]):
    """Create or edit a search."""

    BINDINGS = [("escape", "cancel", "Annuler"), ("ctrl+s", "save", "Enregistrer")]

    def __init__(self, search: Search | None, existing_names: set[str]) -> None:
        super().__init__()
        self.search = search
        # Names already used by *other* searches (case-insensitive).
        self.existing = {n for n in existing_names if not search or n != search.key}

    def compose(self) -> ComposeResult:
        s = self.search
        title = "Modifier la recherche" if s else "Nouvelle recherche"
        countries = set(s.countries) if s else {"fr"}
        with VerticalScroll(id="search-form", classes="dialog form"):
            yield Static(title, classes="dialog-title")
            yield Label("Nom (affiché dans les alertes)")
            yield Input(value=s.name if s else "", placeholder="ex : Switch OLED pas chère", id="f-name")
            yield Label("Mots-clés eBay *  (syntaxe : -mot pour exclure, \"phrase exacte\", (ps5, xbox) = l'un ou l'autre)")
            yield Input(value=s.keywords if s else "", placeholder="ex : nintendo switch oled", id="f-keywords")
            yield Label("Pays à surveiller *  (Espace pour cocher)")
            yield SelectionList[str](
                *(Selection(f"{m.code.upper()} — {m.name} ({m.host})", m.code, m.code in countries)
                  for m in MARKETS.values()),
                id="f-countries",
            )
            with Horizontal(classes="row"):
                with VerticalScroll(classes="col"):
                    yield Label("Prix min")
                    yield Input(value=_fmt_number(s.min_price) if s else "", placeholder="vide = aucun", id="f-min")
                with VerticalScroll(classes="col"):
                    yield Label("Prix max")
                    yield Input(value=_fmt_number(s.max_price) if s else "", placeholder="vide = aucun", id="f-max")
                with VerticalScroll(classes="col"):
                    yield Label("Devise des prix")
                    yield Select(CURRENCY_OPTIONS, value=s.currency if s else "EUR", allow_blank=False, id="f-currency")
            yield Label("Mots exclus (séparés par des virgules)")
            yield Input(value=", ".join(s.exclude) if s else "", placeholder="ex : boite vide, coque, hs", id="f-exclude")
            with Horizontal(classes="row"):
                with VerticalScroll(classes="col"):
                    yield Label("Format")
                    yield Select(BUYING_OPTIONS, value=s.buying_format.value if s else "all", allow_blank=False,
                                 id="f-buying")
                with VerticalScroll(classes="col"):
                    yield Label("État")
                    yield Select(CONDITION_OPTIONS, value=s.condition.value if s else "all", allow_blank=False,
                                 id="f-condition")
                with VerticalScroll(classes="col"):
                    yield Label("Catégorie eBay (n°, optionnel)")
                    yield Input(value=s.category_id if s else "", placeholder="ex : 139971", id="f-category")
            yield Label("Correspondance du titre (tolérante : PS5 = PS 5 = PlayStation 5)")
            yield Select(TITLE_MATCH_OPTIONS, value=s.title_match if s else "default", allow_blank=False,
                         id="f-title-match")
            with Horizontal(classes="row switch-row"):
                yield Label("Active ")
                yield Switch(value=s.enabled if s else True, id="f-enabled")
            yield Static("", id="form-error", classes="error")
            with Horizontal(classes="buttons"):
                yield Button("Enregistrer (Ctrl+S)", variant="success", id="save")
                yield Button("Annuler (Échap)", variant="default", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#f-keywords" if not self.search else "#f-name", Input).focus()

    def _collect(self) -> Search:
        keywords = self.query_one("#f-keywords", Input).value.strip()
        name = self.query_one("#f-name", Input).value.strip() or keywords
        countries = list(self.query_one("#f-countries", SelectionList).selected)
        if not keywords:
            raise ConfigError("Les mots-clés sont obligatoires")
        if not countries:
            raise ConfigError("Coche au moins un pays")
        data = {
            "name": name,
            "keywords": keywords,
            "countries": countries,
            "min_price": _parse_optional_number(self.query_one("#f-min", Input).value, "Prix min"),
            "max_price": _parse_optional_number(self.query_one("#f-max", Input).value, "Prix max"),
            "currency": self.query_one("#f-currency", Select).value,
            "exclude": self.query_one("#f-exclude", Input).value,
            "buying_format": self.query_one("#f-buying", Select).value,
            "condition": self.query_one("#f-condition", Select).value,
            "category_id": self.query_one("#f-category", Input).value.strip(),
            "enabled": self.query_one("#f-enabled", Switch).value,
            "title_match": self.query_one("#f-title-match", Select).value,
        }
        search = Search.from_dict(data)
        if search.key in self.existing:
            raise ConfigError(f"Une recherche s'appelle déjà « {search.name} »")
        return search

    def action_save(self) -> None:
        try:
            search = self._collect()
        except ConfigError as exc:
            self.query_one("#form-error", Static).update(f"⚠ {exc}")
            return
        self.dismiss(search)

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#save")
    def _save(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.action_cancel()


class SettingsScreen(ModalScreen[dict | None]):
    """Edit [general], [api] and [notifications]. Returns the new raw config dict."""

    BINDINGS = [("escape", "cancel", "Annuler"), ("ctrl+s", "save", "Enregistrer")]

    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config

    def compose(self) -> ComposeResult:
        g = self.config.general
        n = self.config.notifications
        with VerticalScroll(id="settings-form", classes="dialog form"):
            yield Static("Paramètres", classes="dialog-title")
            with Horizontal(classes="row"):
                with VerticalScroll(classes="col"):
                    yield Label("Intervalle (secondes, ≥ 15)")
                    yield Input(value=str(g.interval_seconds), id="s-interval")
                with VerticalScroll(classes="col"):
                    yield Label("Annonces lues par page")
                    yield Select([("60", 60), ("120", 120), ("240", 240)], value=g.results_per_page,
                                 allow_blank=False, id="s-ipg")
                with VerticalScroll(classes="col"):
                    yield Label("Source")
                    yield Select([("Automatique (API si clés)", "auto"), ("Pages eBay (html)", "html"),
                                  ("API officielle (api)", "api")], value=g.backend,
                                 allow_blank=False, id="s-backend")
            with Horizontal(classes="row switch-row"):
                yield Label("Tous les mots-clés dans le titre ")
                yield Switch(value=g.strict_title_match, id="s-strict")
                yield Label("   Bip sonore ")
                yield Switch(value=n.sound, id="s-sound")
            yield Static("Notifications Discord / Telegram : onglet ③ Notifications (touche 3)", classes="section")
            yield Static("API eBay officielle (assistant complet : touche K)", classes="section")
            with Horizontal(classes="row"):
                with VerticalScroll(classes="col"):
                    yield Label("Client ID (App ID)")
                    yield Input(value=self.config.api.client_id, id="s-api-id")
                with VerticalScroll(classes="col"):
                    yield Label("Client Secret (Cert ID)")
                    yield Input(value=self.config.api.client_secret, password=True, id="s-api-secret")
            yield Static("", id="settings-error", classes="error")
            with Horizontal(classes="buttons"):
                yield Button("Enregistrer (Ctrl+S)", variant="success", id="save")
                yield Button("Annuler (Échap)", id="cancel")

    def _collect(self) -> dict:
        data = self.config.to_dict()
        interval_raw = self.query_one("#s-interval", Input).value.strip()
        try:
            interval = int(interval_raw)
        except ValueError:
            raise ConfigError(f"Intervalle : « {interval_raw} » n'est pas un nombre entier") from None
        data["general"].update(
            interval_seconds=interval,
            results_per_page=int(self.query_one("#s-ipg", Select).value),
            backend=self.query_one("#s-backend", Select).value,
            strict_title_match=self.query_one("#s-strict", Switch).value,
        )
        data["notifications"]["sound"] = self.query_one("#s-sound", Switch).value
        data["api"]["client_id"] = self.query_one("#s-api-id", Input).value.strip()
        data["api"]["client_secret"] = self.query_one("#s-api-secret", Input).value.strip()
        Config.from_dict(data)   # full validation, raises ConfigError
        return data

    def action_save(self) -> None:
        try:
            data = self._collect()
        except ConfigError as exc:
            self.query_one("#settings-error", Static).update(f"⚠ {exc}")
            return
        self.dismiss(data)

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#save")
    def _save(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.action_cancel()


API_GUIDE = """\
Si eBay affiche « BLOQUÉ (403) », il refuse la lecture de ses pages par un programme.
L'API officielle d'eBay est gratuite, prévue pour ça, et n'est jamais bloquée. 5 minutes, une seule fois :

 1. Va sur developer.ebay.com → « Join » (connexion avec ton compte eBay possible) ;
    la validation du compte développeur peut prendre jusqu'à 1 jour ouvré.
 2. Menu « Application Keys » → donne un nom (ex. ebaywatch) → « Create a keyset » côté PRODUCTION.
 3. Si le keyset est marqué « disabled » : clique « Alerts & Notifications » → Production →
    « Marketplace Account Deletion » → coche « Exempted… » → raison « I do not persist eBay data » → Submit.
 4. Copie ci-dessous l'App ID (Client ID, contient « -PRD- ») et le Cert ID (Client Secret).
"""


class ApiSetupScreen(ModalScreen[dict | None]):
    """Guided setup of the official eBay API keys, with a live verification."""

    BINDINGS = [("escape", "cancel", "Annuler"), ("ctrl+s", "save", "Enregistrer")]

    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config
        self.verified = False

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="api-form", classes="dialog form"):
            yield Static("API officielle eBay", classes="dialog-title")
            yield Static(API_GUIDE, id="api-guide")
            yield Label("App ID (Client ID)")
            yield Input(value=self.config.api.client_id, placeholder="TonNom-ebaywatc-PRD-xxxxxxxxx-xxxxxxxx",
                        id="k-id")
            yield Label("Cert ID (Client Secret)")
            yield Input(value=self.config.api.client_secret, password=True, placeholder="PRD-xxxxxxxxxxxx-xxxx-…",
                        id="k-secret")
            yield Static("", id="api-status")
            with Horizontal(classes="buttons"):
                yield Button("Tester les clés", variant="primary", id="test")
                yield Button("Enregistrer et utiliser l'API (Ctrl+S)", variant="success", id="save")
                yield Button("Annuler (Échap)", id="cancel")

    def _data(self) -> dict:
        data = self.config.to_dict()
        data["api"]["client_id"] = self.query_one("#k-id", Input).value.strip()
        data["api"]["client_secret"] = self.query_one("#k-secret", Input).value.strip()
        data["general"]["backend"] = "auto"
        return data

    def _status(self, text: str, ok: bool | None = None) -> None:
        style = {True: "bold green", False: "bold red", None: "yellow"}[ok]
        from rich.text import Text

        self.query_one("#api-status", Static).update(Text(text, style=style))

    async def _verify(self) -> bool:
        from ..sources.api import verify_credentials

        data = self._data()
        if not data["api"]["client_id"] or not data["api"]["client_secret"]:
            self._status("⚠ Renseigne l'App ID et le Cert ID.", False)
            return False
        try:
            candidate = Config.from_dict(data)
        except ConfigError as exc:
            self._status(f"⚠ {exc}", False)
            return False
        self._status("Vérification auprès d'eBay…")
        ok, message = await verify_credentials(candidate)
        self._status(("✔ " if ok else "✘ ") + message, ok)
        return ok

    @on(Button.Pressed, "#test")
    async def _test(self) -> None:
        self.verified = await self._verify()

    async def action_save(self) -> None:
        if not await self._verify():
            return
        self.dismiss(self._data())

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#save")
    async def _save(self) -> None:
        await self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.action_cancel()


DISCORD_GUIDE = """\
Recevoir les alertes dans un salon Discord :
 1. Sur ton serveur : clic droit sur le salon → « Modifier le salon » → « Intégrations ».
 2. « Webhooks » → « Nouveau webhook » → « Copier l'URL du webhook ».
 3. Colle l'URL ci-dessous, puis « Tester » : un message doit apparaître dans le salon.
"""

TELEGRAM_GUIDE = """\
Recevoir les alertes sur Telegram :
 1. Dans Telegram, ouvre @BotFather → /newbot → choisis un nom : il te donne un TOKEN.
 2. Colle le token ci-dessous, puis ouvre ton nouveau bot et envoie-lui un message (ex. /start).
    (Pour un groupe : ajoute le bot au groupe et écris un message dans le groupe.)
 3. Clique « Détecter mon chat_id », puis « Tester » : le bot doit t'envoyer un message.
"""


class ChannelFormScreen(ModalScreen):
    """Add or edit a Discord webhook / Telegram chat, with live test and chat_id detection."""

    BINDINGS = [("escape", "cancel", "Annuler"), ("ctrl+s", "save", "Enregistrer")]

    def __init__(self, kind: str, channel=None, search_names: list[str] | None = None,
                 existing_names: set[str] | None = None) -> None:
        super().__init__()
        self.kind = kind
        self.channel = channel
        self.search_names = search_names or []
        self.existing = {n.casefold() for n in (existing_names or set())}
        if channel is not None:
            self.existing.discard(channel.name.casefold())

    def compose(self) -> ComposeResult:
        c = self.channel
        title = ("Modifier" if c else "Ajouter") + (" un webhook Discord" if self.kind == "discord" else " un bot Telegram")
        default_name = "Discord" if self.kind == "discord" else "Telegram"
        with VerticalScroll(id="channel-form", classes="dialog form"):
            yield Static(title, classes="dialog-title")
            yield Static(DISCORD_GUIDE if self.kind == "discord" else TELEGRAM_GUIDE, classes="guide")
            yield Label("Nom (pour t'y retrouver)")
            yield Input(value=c.name if c else default_name, id="c-name")
            if self.kind == "discord":
                yield Label("URL du webhook Discord")
                yield Input(value=c.webhook_url if c else "", placeholder="https://discord.com/api/webhooks/…",
                            id="c-url")
            else:
                yield Label("Token du bot (donné par @BotFather)")
                yield Input(value=c.bot_token if c else "", password=True, placeholder="123456789:AAH…",
                            id="c-token")
                yield Label("chat_id")
                with Horizontal(classes="row"):
                    yield Input(value=c.chat_id if c else "", placeholder="détecté automatiquement", id="c-chat")
                    yield Button("Détecter mon chat_id", id="detect", variant="primary")
            if self.search_names:
                yield Label("Recherches envoyées sur ce canal (rien de coché = toutes)")
                selected = {s.casefold() for s in (c.searches if c else [])}
                yield SelectionList[str](
                    *(Selection(name, name, name.casefold() in selected) for name in self.search_names),
                    id="c-searches",
                )
            with Horizontal(classes="row switch-row"):
                yield Label("Actif ")
                yield Switch(value=c.enabled if c else True, id="c-enabled")
            yield Static("", id="channel-status")
            with Horizontal(classes="buttons"):
                yield Button("Tester", id="test", variant="primary")
                yield Button("Enregistrer (Ctrl+S)", id="save", variant="success")
                yield Button("Annuler (Échap)", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#c-url" if self.kind == "discord" else "#c-token", Input).focus()

    def _status(self, text: str, ok: bool | None = None) -> None:
        from rich.text import Text

        style = {True: "bold green", False: "bold red", None: "yellow"}[ok]
        self.query_one("#channel-status", Static).update(Text(text, style=style))

    def _collect(self):
        from ..config import NotificationChannel

        searches = list(self.query_one("#c-searches", SelectionList).selected) if self.search_names else []
        channel = NotificationChannel(
            kind=self.kind,
            name=self.query_one("#c-name", Input).value.strip(),
            webhook_url=self.query_one("#c-url", Input).value.strip() if self.kind == "discord" else "",
            bot_token=self.query_one("#c-token", Input).value.strip() if self.kind == "telegram" else "",
            chat_id=self.query_one("#c-chat", Input).value.strip() if self.kind == "telegram" else "",
            enabled=self.query_one("#c-enabled", Switch).value,
            searches=searches,
        )
        problem = channel.problem()
        if problem:
            raise ConfigError(problem)
        if channel.name.casefold() in self.existing:
            raise ConfigError(f"un canal s'appelle déjà « {channel.name} »")
        return channel

    @on(Button.Pressed, "#detect")
    async def _detect(self) -> None:
        from ..notifiers import telegram_detect_chats

        token = self.query_one("#c-token", Input).value.strip()
        if not token:
            self._status("⚠ Colle d'abord le token du bot.", False)
            return
        self._status("Recherche des conversations du bot…")
        username, chats, error = await telegram_detect_chats(token)
        if error:
            self._status(f"✘ {error}", False)
            return
        if not chats:
            who = f"@{username}" if username else "ton bot"
            self._status(f"Aucun message reçu pour l'instant : ouvre {who} dans Telegram, envoie-lui un message "
                         "(ex. /start), puis reclique « Détecter ».", None)
            return
        self.query_one("#c-chat", Input).value = chats[0][0]
        others = f" (autres : {', '.join(f'{cid} {d}' for cid, d in chats[1:4])})" if len(chats) > 1 else ""
        self._status(f"✔ chat_id trouvé : {chats[0][0]} — {chats[0][1]}{others}. Clique « Tester ».", True)

    @on(Button.Pressed, "#test")
    async def _test(self) -> None:
        from ..notifiers import send_test

        try:
            channel = self._collect()
        except ConfigError as exc:
            self._status(f"⚠ {exc}", False)
            return
        self._status("Envoi d'un message de test…")
        ok, message = await send_test(channel)
        self._status(("✔ " if ok else "✘ ") + message, ok)

    def action_save(self) -> None:
        try:
            channel = self._collect()
        except ConfigError as exc:
            self._status(f"⚠ {exc}", False)
            return
        self.dismiss(channel)

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#save")
    def _save(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.action_cancel()
