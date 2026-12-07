"""Command line entry point.

    python -m ebaywatch                 interface terminal (par défaut)
    python -m ebaywatch run             mode console sans interface (serveur, VPS…)
    python -m ebaywatch search "ps5" -c fr uk   recherche ponctuelle, affiche les résultats
    python -m ebaywatch doctor          diagnostic complet (réseau, parsing, notifications)
    python -m ebaywatch test-notify     envoie une notification de test
    python -m ebaywatch setup-api       configure l'API officielle eBay (si les pages sont bloquées)
    python -m ebaywatch selftest        vérifie toute la chaîne localement (sans Internet)
    python -m ebaywatch init            crée config.toml à partir du modèle
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import time
from importlib import resources
from pathlib import Path

import httpx
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import Config, ConfigError, Search
from .engine import ExistingListings, LogEvent, NewListing
from .filters import ListingFilter
from .markets import MARKETS, get_market
from .models import Listing
from .notifiers import build_notifiers
from .runtime import build_runtime
from .sources import create_source
from .sources.base import BlockedSourceError, SourceError
from .sources.html import build_search_url

console = Console(highlight=False)


def template_text() -> str:
    return resources.files("ebaywatch").joinpath("data/config.example.toml").read_text(encoding="utf-8")


def ensure_config(path: Path) -> bool:
    """Create the config file from the template if it does not exist. Returns True if created."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(template_text(), encoding="utf-8")
    return True


def load_config(path: Path) -> Config:
    if ensure_config(path):
        console.print(f"[green]✔ Fichier de configuration créé :[/] {path.resolve()}")
    return Config.load(path)


def _listing_table(listings: list[tuple[Listing, str]], title: str) -> Table:
    table = Table(title=title, show_lines=False, expand=True)
    table.add_column("Pays", width=4)
    table.add_column("ID", width=13, style="dim")
    table.add_column("Titre", ratio=3, overflow="fold")
    table.add_column("Prix", justify="right", style="bold", width=13)
    table.add_column("Livraison", ratio=1, overflow="fold")
    table.add_column("Filtre", ratio=1, overflow="fold")
    for listing, verdict in listings:
        table.add_row(listing.market.upper(), listing.item_id, listing.title, listing.display_price,
                      listing.shipping_text, verdict)
    return table


# --------------------------------------------------------------------- run
async def _run_headless(config: Config) -> int:
    def on_event(event) -> None:
        if isinstance(event, NewListing):
            l = event.listing
            market = get_market(l.market)
            console.print(
                f"[bold green]🆕 {time.strftime('%H:%M:%S')}[/] [cyan]{market.code.upper()}[/] "
                f"[magenta]{l.search_name}[/] — {l.title} — [bold]{l.display_price}[/] {l.shipping_text}\n"
                f"   [link={l.url}]{l.url}[/link]",
                markup=True, highlight=False,
            )
            if config.notifications.sound:
                console.bell()
        elif isinstance(event, ExistingListings):
            top = event.listings[0]
            console.print(f"[dim]{time.strftime('%H:%M:%S')}  {event.target.label} : {len(event.listings)} annonce(s) "
                          f"déjà en ligne, ex. « {top.title[:60]} » — {top.display_price} (aperçu, pas d'alerte)[/]",
                          markup=True, highlight=False)
        elif isinstance(event, LogEvent):
            style = {"warning": "yellow", "error": "bold red"}.get(event.level, "dim")
            console.print(f"[{style}]{time.strftime('%H:%M:%S')}  {event.message}[/]", markup=True)

    runtime = build_runtime(config, on_event=on_event,
                            on_notify_error=lambda m: console.print(f"[yellow]{m}[/]"))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):   # Windows
            pass
    await runtime.engine.start()
    console.print("[dim]Ctrl+C pour arrêter.[/]")
    try:
        await stop.wait()
    except asyncio.CancelledError:
        pass
    finally:
        await runtime.aclose()
        runtime.store.close()
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if not any(s.enabled for s in config.searches):
        console.print("[red]Aucune recherche active dans la configuration.[/]")
        return 1
    try:
        return asyncio.run(_run_headless(config))
    except KeyboardInterrupt:
        console.print("\n[dim]Arrêt.[/]")
        return 0


# ------------------------------------------------------------------ search
async def _search_once(config: Config, search: Search, show_all: bool) -> int:
    source = create_source(config)
    flt = ListingFilter(search, config)
    status = 0
    try:
        for code in search.countries:
            market = get_market(code)
            console.print(f"[dim]GET {build_search_url(search, market, config)}[/]")
            started = time.monotonic()
            try:
                listings = await source.search(search, market)
            except BlockedSourceError as exc:
                console.print(f"[bold red]✘ {market.host} : {exc}[/]")
                status = 2
                continue
            except SourceError as exc:
                console.print(f"[red]✘ {market.host} : {exc}[/]")
                status = 2
                continue
            rows = []
            kept = 0
            for listing in listings:
                decision = flt.check(listing)
                kept += decision.accepted
                if decision.accepted or show_all:
                    rows.append((listing, "✔" if decision.accepted else f"✘ {decision.reason}"))
            elapsed = time.monotonic() - started
            console.print(_listing_table(
                rows, f"{market.host} — {len(listings)} annonces lues, {kept} retenues "
                      f"({elapsed:.1f} s) — les plus récentes en premier"))
    finally:
        await source.aclose()
    return status


def cmd_search(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    try:
        search = Search.from_dict({
            "name": "recherche ponctuelle",
            "keywords": args.keywords,
            "countries": args.countries,
            "min_price": args.min_price,
            "max_price": args.max_price,
            "currency": args.currency,
            "exclude": args.exclude or [],
            "buying_format": args.format,
            "condition": args.condition,
        })
    except ConfigError as exc:
        console.print(f"[red]{exc}[/]")
        return 1
    return asyncio.run(_search_once(config, search, args.all))


# ------------------------------------------------------------------ doctor
async def _doctor(config: Config, countries: list[str], keywords: str) -> int:
    ok = True
    console.rule("[bold]Diagnostic eBay Watcher")
    backend = config.effective_backend
    label = "API officielle eBay" if backend == "api" else "lecture des pages eBay (html)"
    console.print(f"Version {__version__} — Python {sys.version.split()[0]} — source : [bold]{label}[/]")
    console.print(f"Configuration : {config.path}")
    console.print(f"Base de données : {config.database_path}")
    console.print(f"Recherches : {len(config.searches)} ({sum(s.enabled for s in config.searches)} actives)\n")

    probe = Search(name="doctor", keywords=keywords, countries=countries)
    blocked = False
    try:
        source = create_source(config)
    except ValueError as exc:            # e.g. sandbox keys
        console.print(f"[bold red]✘ {exc}[/]")
        return 2
    table = Table(title=f"Test de recherche « {keywords} » (tri : plus récentes)")
    for col in ("Pays", "Résultat", "Annonces", "Temps", "Exemple (la plus récente)"):
        table.add_column(col, overflow="fold")
    try:
        for code in countries:
            market = get_market(code)
            started = time.monotonic()
            try:
                listings = await source.search(probe, market)
            except BlockedSourceError as exc:
                ok = False
                blocked = True
                table.add_row(market.host, "[bold red]BLOQUÉ[/]", "-", f"{time.monotonic() - started:.1f}s", str(exc))
                continue
            except SourceError as exc:
                ok = False
                table.add_row(market.host, "[red]ERREUR[/]", "-", f"{time.monotonic() - started:.1f}s", str(exc))
                if "identifiants refusés" in str(exc):
                    break                    # same keys for every country: no need to repeat
                continue
            elapsed = f"{time.monotonic() - started:.1f}s"
            if not listings:
                ok = False
                detail = "Page reçue mais aucune annonce reconnue (mise en page eBay modifiée ?)"
                page = getattr(source, "last_html", {}).get(code)
                if page:
                    dump = Path(f"debug_{market.host}.html").resolve()
                    dump.write_text(page, encoding="utf-8")
                    detail += f"\nPage enregistrée : {dump}"
                table.add_row(market.host, "[yellow]0 annonce[/]", "0", elapsed, detail)
                continue
            sample = listings[0]
            with_price = sum(1 for l in listings if l.price is not None)
            table.add_row(market.host, "[green]OK[/]", f"{len(listings)} ({with_price} avec prix)", elapsed,
                          f"{sample.title[:60]} — {sample.display_price}\n{sample.url}")
    finally:
        await source.aclose()
    console.print(table)

    n = config.notifications
    console.print("\n[bold]Notifications[/]")
    if not n.channels:
        console.print("  aucun canal (onglet ③ Notifications dans l'interface, ou add-discord / add-telegram)")
    for channel in n.channels:
        state = "actif" if channel.enabled and channel.complete else "désactivé"
        scope = ", ".join(channel.searches) if channel.searches else "toutes les recherches"
        console.print(f"  {channel.kind.capitalize():<8} « {channel.name} » — {channel.destination} — {state} — {scope}")
    console.print("  (test-notify pour envoyer un message de test sur chaque canal)\n")
    if ok:
        console.print("[bold green]✔ Tout fonctionne. Lance l'interface : run.bat (ou ./run.sh)[/]")
    elif blocked and backend == "html":
        console.print(
            "[bold red]eBay bloque la lecture de ses pages depuis ta connexion.[/]\n"
            "Solution fiable et gratuite : l'API officielle eBay (jamais bloquée).\n"
            "  → lance [bold]run.bat setup-api[/] (ou touche [bold]K[/] dans l'interface) et suis les étapes."
        )
    else:
        console.print("[bold yellow]⚠ Au moins un pays a échoué (voir le tableau ci-dessus).[/]")
    return 0 if ok else 2


def cmd_doctor(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    countries = args.countries or sorted({c for s in config.searches for c in s.countries}) or ["fr"]
    return asyncio.run(_doctor(config, countries, args.keywords))


# ------------------------------------------------------------- test-notify
async def _test_notify(config: Config) -> int:
    from .notifiers import send_test

    channels = config.notifications.active()
    if not channels:
        console.print("[yellow]Aucun canal actif : ajoute un webhook Discord ou un bot Telegram "
                      "(onglet ③ Notifications, ou commandes add-discord / add-telegram).[/]")
        return 1
    status = 0
    async with httpx.AsyncClient(timeout=15) as client:
        for channel in channels:
            ok, message = await send_test(channel, client)
            console.print(f"[green]✔ {message}[/]" if ok else f"[red]✘ {message}[/]")
            status = status if ok else 2
    return status


def cmd_test_notify(args: argparse.Namespace) -> int:
    return asyncio.run(_test_notify(load_config(args.config)))


API_STEPS = """[bold]Configuration de l'API officielle eBay[/] (gratuite, 5 minutes, une seule fois)

 1. Va sur [link=https://developer.ebay.com]https://developer.ebay.com[/link] → « Join » (tu peux utiliser ton compte eBay).
    La validation du compte développeur peut prendre jusqu'à 1 jour ouvré.
 2. Menu « Application Keys » → donne un nom (ex. ebaywatch) → « Create a keyset » côté [bold]PRODUCTION[/].
 3. Si le keyset est marqué « disabled » : « Alerts & Notifications » → Production →
    « Marketplace Account Deletion » → coche « Exempted… » → raison « I do not persist eBay data » → Submit.
 4. Copie ici l'[bold]App ID[/] (Client ID, contient « -PRD- ») et le [bold]Cert ID[/] (Client Secret).
"""


async def _setup_api(config: Config, client_id: str, client_secret: str) -> int:
    from .sources.api import verify_credentials

    data = config.to_dict()
    data["api"]["client_id"] = client_id.strip()
    data["api"]["client_secret"] = client_secret.strip()
    data["general"]["backend"] = "auto"
    try:
        candidate = Config.from_dict(data, config.path)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/]")
        return 1
    console.print("Vérification auprès d'eBay…")
    ok, message = await verify_credentials(candidate)
    if not ok:
        console.print(f"[bold red]✘ {message}[/]\nRien n'a été enregistré.")
        return 2
    candidate.save()
    console.print(f"[bold green]✔ {message}[/]")
    console.print(f"Clés enregistrées dans {candidate.path}. Le bot utilise maintenant l'API officielle eBay.\n"
                  "Lance l'interface : [bold]run.bat[/] (ou ./run.sh)")
    return 0


def cmd_setup_api(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    client_id, client_secret = args.client_id, args.client_secret
    if not client_id or not client_secret:
        console.print(API_STEPS)
        try:
            client_id = client_id or input("App ID (Client ID)     : ").strip()
            client_secret = client_secret or input("Cert ID (Client Secret): ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\nAnnulé.")
            return 1
    if not client_id or not client_secret:
        console.print("[red]App ID et Cert ID sont obligatoires.[/]")
        return 1
    return asyncio.run(_setup_api(config, client_id, client_secret))


def cmd_selftest(args: argparse.Namespace) -> int:
    from .selftest import run_selftest

    console.rule("[bold]Auto-test eBay Watcher")
    console.print("[dim]Toute la chaîne est testée sur cet ordinateur contre un faux eBay local "
                  "(rien n'est envoyé sur Internet).[/]\n")

    def report(ok: bool, title: str, detail: str) -> None:
        mark = "[bold green]✔[/]" if ok else "[bold red]✘[/]"
        console.print(f" {mark} {title}" + (f"  [dim]{detail}[/]" if detail else ""))

    started = time.monotonic()
    ok = asyncio.run(run_selftest(report))
    console.print()
    if ok:
        console.print(f"[bold green]✔ Tout fonctionne ({time.monotonic() - started:.1f} s).[/] "
                      "Prochaine étape : [bold]run.bat doctor[/] pour tester la connexion à eBay.")
        return 0
    console.print("[bold red]✘ Au moins un test a échoué.[/] Envoie cette sortie au développeur.")
    return 2


def _unique_name(base: str, existing: list[str]) -> str:
    taken = {e.casefold() for e in existing}
    name, n = base, 2
    while name.casefold() in taken:
        name, n = f"{base} {n}", n + 1
    return name


def cmd_add_discord(args: argparse.Namespace) -> int:
    from .config import NotificationChannel
    from .notifiers import send_test

    config = load_config(args.config)
    existing = [c.name for c in config.notifications.channels]
    channel = NotificationChannel("discord", _unique_name(args.name or "Discord", existing),
                                  webhook_url=args.webhook_url.strip(), searches=args.searches or [])
    problem = channel.problem()
    if problem:
        console.print(f"[red]✘ {problem}[/]")
        return 1
    ok, message = asyncio.run(send_test(channel))
    if not ok and not args.force:
        console.print(f"[red]✘ {message}[/]\nRien n'a été enregistré (--force pour enregistrer quand même).")
        return 2
    config.notifications.channels.append(channel)
    config.save()
    console.print(f"[green]✔ {message}[/]\nCanal Discord « {channel.name} » enregistré.")
    return 0


def cmd_add_telegram(args: argparse.Namespace) -> int:
    from .config import NotificationChannel
    from .notifiers import send_test, telegram_detect_chats

    config = load_config(args.config)
    token = args.bot_token.strip()
    chat_id = (args.chat_id or "").strip()
    if not chat_id:
        username, chats, error = asyncio.run(telegram_detect_chats(token))
        if error or not chats:
            console.print(f"[red]✘ {error or 'aucune conversation trouvée'}[/]")
            if username:
                console.print(f"Envoie un message (par ex. /start) à [bold]@{username}[/] sur Telegram, puis relance.")
            return 2
        chat_id = chats[0][0]
        console.print(f"chat_id détecté : [bold]{chat_id}[/] — {chats[0][1]}")
    existing = [c.name for c in config.notifications.channels]
    channel = NotificationChannel("telegram", _unique_name(args.name or "Telegram", existing), bot_token=token,
                                  chat_id=chat_id, searches=args.searches or [])
    problem = channel.problem()
    if problem:
        console.print(f"[red]✘ {problem}[/]")
        return 1
    ok, message = asyncio.run(send_test(channel))
    if not ok and not args.force:
        console.print(f"[red]✘ {message}[/]\nRien n'a été enregistré (--force pour enregistrer quand même).")
        return 2
    config.notifications.channels.append(channel)
    config.save()
    console.print(f"[green]✔ {message}[/]\nCanal Telegram « {channel.name} » enregistré.")
    return 0


def cmd_add_search(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    try:
        search = Search.from_dict({
            "name": _unique_name(args.name or args.keywords, [s.name for s in config.searches]),
            "keywords": args.keywords, "countries": args.countries,
            "min_price": args.min_price, "max_price": args.max_price, "currency": args.currency,
            "exclude": args.exclude or [],
        })
    except ConfigError as exc:
        console.print(f"[red]{exc}[/]")
        return 1
    config.searches.append(search)
    config.save()
    console.print(f"[green]✔ Recherche « {search.name} » ajoutée[/] ({', '.join(search.countries)}).")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    if args.config.exists() and not args.force:
        console.print(f"[yellow]{args.config} existe déjà (utilise --force pour l'écraser).[/]")
        return 1
    args.config.write_text(template_text(), encoding="utf-8")
    console.print(f"[green]✔ {args.config.resolve()} créé.[/]")
    return 0


def cmd_tui(args: argparse.Namespace) -> int:
    from .tui import EbayWatchApp

    config = load_config(args.config)
    EbayWatchApp(config, autostart=not args.no_autostart).run()
    return 0


# -------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ebaywatch", description="Surveille les nouvelles annonces eBay.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-f", "--config", type=Path, default=Path("config.toml"),
                        help="fichier de configuration (défaut : ./config.toml)")
    parser.add_argument("-v", "--verbose", action="store_true", help="journal détaillé dans ebaywatch.log")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("tui", help="interface terminal (défaut)")
    p.add_argument("--no-autostart", action="store_true", help="ne pas démarrer la surveillance au lancement")
    p.set_defaults(func=cmd_tui)

    p = sub.add_parser("run", help="surveillance en mode console, sans interface")
    p.set_defaults(func=cmd_run)

    countries_help = "pays : " + " ".join(MARKETS)
    p = sub.add_parser("search", help="recherche ponctuelle (affiche les annonces les plus récentes)")
    p.add_argument("keywords")
    p.add_argument("-c", "--countries", nargs="+", default=["fr"], help=countries_help)
    p.add_argument("--min-price", type=float)
    p.add_argument("--max-price", type=float)
    p.add_argument("--currency", default="EUR")
    p.add_argument("--exclude", nargs="*")
    p.add_argument("--format", choices=["all", "bin", "auction"], default="all")
    p.add_argument("--condition", choices=["all", "new", "used"], default="all")
    p.add_argument("--all", action="store_true", help="afficher aussi les annonces rejetées par les filtres")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("doctor", help="diagnostic : teste chaque pays et les notifications")
    p.add_argument("-c", "--countries", nargs="+", help=countries_help)
    p.add_argument("-k", "--keywords", default="iphone", help="mot-clé de test (défaut : iphone)")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("test-notify", help="envoie une notification de test")
    p.set_defaults(func=cmd_test_notify)

    p = sub.add_parser("setup-api", help="configure les clés de l'API officielle eBay (recommandé)")
    p.add_argument("--client-id", help="App ID (sinon demandé)")
    p.add_argument("--client-secret", help="Cert ID (sinon demandé)")
    p.set_defaults(func=cmd_setup_api)

    p = sub.add_parser("add-discord", help="ajoute un webhook Discord (testé avant d'être enregistré)")
    p.add_argument("webhook_url")
    p.add_argument("--name")
    p.add_argument("--searches", nargs="*", help="seulement ces recherches (par défaut : toutes)")
    p.add_argument("--force", action="store_true", help="enregistrer même si le message de test échoue")
    p.set_defaults(func=cmd_add_discord)

    p = sub.add_parser("add-telegram", help="ajoute un bot Telegram (chat_id détecté automatiquement)")
    p.add_argument("bot_token")
    p.add_argument("--chat-id", help="sinon détecté : envoie d'abord un message à ton bot")
    p.add_argument("--name")
    p.add_argument("--searches", nargs="*", help="seulement ces recherches (par défaut : toutes)")
    p.add_argument("--force", action="store_true", help="enregistrer même si le message de test échoue")
    p.set_defaults(func=cmd_add_telegram)

    p = sub.add_parser("add-search", help="ajoute une recherche (mots-clés)")
    p.add_argument("keywords")
    p.add_argument("-c", "--countries", nargs="+", default=["fr"], help=countries_help)
    p.add_argument("--name")
    p.add_argument("--min-price", type=float)
    p.add_argument("--max-price", type=float)
    p.add_argument("--currency", default="EUR")
    p.add_argument("--exclude", nargs="*")
    p.set_defaults(func=cmd_add_search)

    p = sub.add_parser("selftest", help="vérifie toute la chaîne sur cet ordinateur (sans Internet)")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("init", help="crée config.toml à partir du modèle")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        filename="ebaywatch.log" if args.verbose else None,
        level=logging.DEBUG if args.verbose else logging.CRITICAL,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.command is None:
        args.func = cmd_tui
        args.no_autostart = False
    try:
        return args.func(args)
    except ConfigError as exc:
        console.print(f"[bold red]Erreur de configuration :[/] {exc}")
        return 1
    except ValueError as exc:
        console.print(f"[bold red]Erreur :[/] {exc}")
        return 1
