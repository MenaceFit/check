"""Self-test: runs the whole chain on this computer against a local fake eBay + Discord.

It proves that the installation works (parsing, filters, detection of new listings,
storage, notifications, official-API client) independently of eBay's availability.
Nothing is sent to the Internet.
"""

from __future__ import annotations

import base64
import html
import json
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from .config import Config
from .engine import Engine, NewListing
from .markets import get_market
from .notifiers import DiscordNotifier, Dispatcher
from .parser import parse_search_page
from .sources.api import ApiSource
from .sources.html import HtmlSource
from .store import Store

FAKE_ID = "SelfTest-ebaywatc-PRD-000000000-00000000"
FAKE_SECRET = "PRD-000000000000-0000-0000-0000-0000"


def scard_page(items: list[tuple[str, str, str]], host: str = "www.ebay.fr") -> str:
    """A search page in eBay's current "s-card" markup."""
    cards = []
    for item_id, title, price in items:
        t = html.escape(title)
        cards.append(
            f'<li class="s-card s-card--horizontal" data-listingid="{item_id}"><div class="su-card-container">'
            f'<a class="su-link" href="https://{host}/itm/{item_id}?hash=x"><img class="s-card__image" '
            f'src="https://i.ebayimg.com/images/g/{item_id}/s-l140.webp" alt="{t}"></a>'
            f'<a class="su-link" href="https://{host}/itm/{item_id}?hash=x"><div class="s-card__title">'
            f'<span class="su-styled-text primary">{t}</span><span class="clipped">Opens in a new window</span>'
            f'</div></a><div class="s-card__attribute-row"><span class="s-card__price">{html.escape(price)}</span>'
            f'</div><div class="s-card__attribute-row"><span>+5,00 EUR livraison</span></div></div></li>'
        )
    return ('<!DOCTYPE html><html><body><div id="srp-river-results"><ul class="srp-results srp-list">'
            + "".join(cards) + "</ul></div></body></html>")


def search_evo_page(items: list[tuple[str, str, str]]) -> str:
    """A search page in eBay's newer "search-evo" markup (rolling out on .co.uk / .com)."""
    cards = "".join(
        f'<div class="su-item-card s-item-card--search-evo"><a class="su-item-card__link" '
        f'href="https://www.ebay.co.uk/itm/{i}"><h3 class="su-item-card__title"><span>{html.escape(t)}</span>'
        f'</h3></a><span class="su-item-card__price">{html.escape(p)}</span></div>'
        for i, t, p in items
    )
    return f'<html><body><div class="srp-river-main">{cards}</div></body></html>'


def legacy_page(items: list[tuple[str, str, str]]) -> str:
    """A search page in eBay's legacy "s-item" markup."""
    cards = "".join(
        f'<li class="s-item"><a class="s-item__link" href="https://www.ebay.de/itm/{i}">'
        f'<div class="s-item__title"><span role="heading">{html.escape(t)}</span></div></a>'
        f'<span class="s-item__price">{html.escape(p)}</span></li>'
        for i, t, p in items
    )
    return f'<html><body><ul class="srp-results">{cards}</ul></body></html>'


class _FakeServer:
    """Local HTTP server imitating eBay search pages, the Browse API and a Discord webhook."""

    def __init__(self) -> None:
        self.pages: dict[str, str] = {}
        self.api_items: dict[str, list[dict]] = {}
        self.discord: list[dict] = []
        self.lock = threading.Lock()
        state = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _send(self, status: int, body: str, ctype: str) -> None:
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                url = urlparse(self.path)
                if url.path == "/buy/browse/v1/item_summary/search":
                    ok = self.headers.get("Authorization") == "Bearer selftest-token"
                    market = self.headers.get("X-EBAY-C-MARKETPLACE-ID", "")
                    with state.lock:
                        items = state.api_items.get(market, [])
                    if not ok or parse_qs(url.query).get("sort") != ["newlyListed"]:
                        self._send(400, "{}", "application/json")
                    else:
                        self._send(200, json.dumps({"itemSummaries": items}), "application/json")
                    return
                market = url.path.strip("/").split("/")[0]
                with state.lock:
                    page = state.pages.get(market, scard_page([]))
                self._send(200, page, "text/html; charset=utf-8")

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
                if self.path == "/identity/v1/oauth2/token":
                    creds = base64.b64decode(self.headers.get("Authorization", "Basic ")[6:]).decode()
                    if creds == f"{FAKE_ID}:{FAKE_SECRET}" and b"client_credentials" in body:
                        self._send(200, json.dumps({"access_token": "selftest-token", "expires_in": 7200}),
                                   "application/json")
                    else:
                        self._send(401, json.dumps({"error": "invalid_client"}), "application/json")
                    return
                with state.lock:
                    state.discord.append(json.loads(body or b"{}"))
                self.send_response(204)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "_FakeServer":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()


def _api_item(item_id: str, title: str, price: str) -> dict:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"itemId": f"v1|{item_id}|0", "legacyItemId": item_id, "title": title,
            "price": {"value": price, "currency": "EUR"}, "buyingOptions": ["FIXED_PRICE"],
            "itemCreationDate": now, "image": {"imageUrl": f"https://i.ebayimg.com/images/g/{item_id}/s-l225.jpg"}}


async def run_selftest(report: Callable[[bool, str, str], None]) -> bool:
    """Run every check; ``report(ok, title, detail)`` is called after each one. Returns True if all pass."""
    results: list[bool] = []

    def check(ok: bool, title: str, detail: str = "") -> bool:
        results.append(ok)
        report(ok, title, detail)
        return ok

    # 1. Parsing of the three eBay layouts
    for name, page, market, expected in (
        ("s-card (actuelle)", scard_page([("226000000001", "Nintendo Switch OLED", "249,00 EUR")]), "fr", 249.0),
        ("search-evo (nouvelle)", search_evo_page([("406000000001", "Switch OLED White", "£199.99")]), "uk", 199.99),
        ("s-item (ancienne)", legacy_page([("176000000001", "Switch OLED Weiß", "219,00 EUR")]), "de", 219.0),
    ):
        started = time.perf_counter()
        listings = parse_search_page(page, get_market(market)).listings
        ok = len(listings) == 1 and listings[0].price == expected
        check(ok, f"Lecture des pages eBay — mise en page {name}",
              f"{listings[0].title} — {listings[0].display_price} ({(time.perf_counter() - started) * 1000:.0f} ms)"
              if listings else "aucune annonce reconnue")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, _FakeServer() as fake:
        searches = [{"name": "Switch OLED", "keywords": "switch oled", "countries": ["fr"], "max_price": 300,
                     "exclude": ["boite vide"]}]
        config = Config.from_dict({"general": {"min_delay_per_host": 0, "database": str(Path(tmp) / "t.db")},
                                   "searches": searches})
        http = httpx.AsyncClient(timeout=10)
        try:
            # 2. Full chain with page reading
            fake.pages["fr"] = scard_page([("226000000002", "Switch OLED blanche", "200,00 EUR"),
                                           ("226000000001", "Switch OLED rouge", "210,00 EUR")])
            source = HtmlSource(config, client=http, base_url_override={"fr": f"{fake.url}/fr"})
            dispatcher = Dispatcher([DiscordNotifier(f"{fake.url}/discord", http)])
            store = Store(config.database_path)
            alerts: list[str] = []
            engine = Engine(config, source, store, dispatcher, interval=1, min_delay_per_host=0,
                            on_event=lambda e: alerts.append(e.listing.title) if isinstance(e, NewListing) else None)
            dispatcher.start()
            await engine.run_once()
            check(not alerts, "Démarrage : annonces déjà en ligne mémorisées sans alerte", "2 annonces mémorisées")

            fake.pages["fr"] = scard_page([
                ("226000000005", "Switch OLED boite vide", "30,00 EUR"),
                ("226000000004", "Switch OLED Zelda collector", "450,00 EUR"),
                ("226000000003", "Switch OLED neuve sous blister", "289,00 EUR"),
                ("226000000002", "Switch OLED blanche", "200,00 EUR"),
                ("226000000001", "Switch OLED rouge", "210,00 EUR"),
            ])
            await engine.run_once()
            await dispatcher.drain(10)
            check(alerts == ["Switch OLED neuve sous blister"], "Nouvelle annonce détectée (lecture des pages)",
                  f"alertes : {alerts}")
            check(len(alerts) == 1, "Filtres appliqués (mot exclu « boite vide », prix max 300 €)",
                  "2 annonces écartées comme prévu" if len(alerts) == 1 else "filtre incorrect")
            check(len(fake.discord) == 1 and fake.discord[0]["embeds"][0]["title"] == "Switch OLED neuve sous blister",
                  "Notification envoyée (webhook Discord simulé)",
                  f"{len(fake.discord)} message(s) reçu(s)")
            await engine.run_once()
            check(len(alerts) == 1, "Pas de doublon au passage suivant", "")
            await dispatcher.stop()
            store.close()

            # 3. Memory survives a restart
            store2 = Store(config.database_path)
            engine2 = Engine(config, source, store2, None, interval=1, min_delay_per_host=0)
            results_restart = await engine2.run_once()
            check(all(v == [] for v in results_restart.values()) and store2.count_listings() == 1,
                  "Mémoire conservée après redémarrage (aucune alerte répétée)", "")
            store2.close()

            # 4. Official API client
            api_config = Config.from_dict({
                "general": {"min_delay_per_host": 0, "database": str(Path(tmp) / "api.db")},
                "api": {"client_id": FAKE_ID, "client_secret": FAKE_SECRET}, "searches": searches})
            fake.api_items["EBAY_FR"] = [_api_item("226100000001", "Switch OLED bleue", "199.00")]
            api_source = ApiSource(api_config, client=http, api_root=fake.url)
            api_engine = Engine(api_config, api_source, Store(":memory:"), None, interval=1, min_delay_per_host=0)
            await api_engine.run_once()
            fake.api_items["EBAY_FR"].insert(0, _api_item("226100000002", "Switch OLED Mario edition", "259.00"))
            new = list((await api_engine.run_once()).values())[0]
            check(isinstance(new, list) and [l.title for l in new] == ["Switch OLED Mario edition"],
                  "API officielle : authentification + nouvelle annonce détectée",
                  f"{new[0].title} — {new[0].display_price}" if isinstance(new, list) and new else str(new))
        finally:
            await http.aclose()

    return all(results)
