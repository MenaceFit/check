import pytest

from ebaywatch.config import Config, Search
from ebaywatch.filters import ListingFilter
from ebaywatch.matching import normalize_title, parse_query
from ebaywatch.models import Listing


def matches(query: str, title: str) -> bool:
    parsed = parse_query(query)
    t = normalize_title(title)
    return all(g.matches(t) for g in parsed.required) and not any(g.matches(t) for g in parsed.excluded)


@pytest.mark.parametrize("query,title,expected", [
    # spacing / punctuation / case / accents
    ("ps5", "PS-5 Slim", True),
    ("ps5", "PS 5 console", True),
    ("ps5", "PS50 thing", False),
    ("iphone 15 pro", "Apple iPhone15 Pro 256Go", True),
    ("iphone15", "iPhone 15 noir", True),
    ("iphone 15", "iPhone 150", False),
    ("nintendo switch oled", "Console Nintendo-Switch OLED", True),
    ("pokémon", "POKEMON cartes", True),
    ("rtx 4090", "RTX4090 Founders Edition", True),
    ("switch 2", "Nintendo Switch 2 neuve", True),
    ("switch 2", "Switch 20 jeux", False),
    ("t-shirt", "Tshirt vintage", True),
    # equivalent names (both directions)
    ("ps5", "Sony PlayStation 5 Disc Edition", True),
    ("playstation 5 slim", "PS5 Slim 1TB", True),
    ("xbox series x", "Microsoft XSX 1To", True),
    ("gameboy color", "Game Boy Color jaune", True),
    ("ps4", "PS5 neuve", False),
    # eBay syntax
    ("(ps5, xbox) manette", "Manette Xbox Series", True),
    ("(ps5, xbox) manette", "Manette Switch Pro", False),
    ('"switch oled"', "Switch OLED blanche", True),
    ("pokémon -lot", "Pokemon carte rare", True),
    ("pokémon -lot", "Pokemon LOT de cartes", False),
    ("switch -(lite, boite)", "Switch Lite turquoise", False),
    ("lego 42143", "LEGO Technic 42143 Ferrari", True),
    # real titles seen on the eBay API (missed by the previous strict matcher)
    ("ps5", "PlayStation 5 Digital Edition 825GB + 2 DualSense Controllers | Brand New Sealed", True),
    ("ps5", "Call Of Duty Black Ops 7 PlayStation 5 Video Game BO7", True),
    # real noise seen on the eBay API (must stay rejected)
    ("nintendo switch", "1PCS New For INS-M08-B01PO-T3 Proximity Switch Sensor *mq", False),
    ("nintendo switch", "1C0941531A Headlight Fog Lamp Switch FIT Golf Passat Beetle", False),
])
def test_matching(query, title, expected):
    assert matches(query, title) is expected


def _filter(**search) -> ListingFilter:
    return ListingFilter(Search.from_dict({"keywords": "nintendo switch", **search}), Config())


def _l(title: str) -> Listing:
    return Listing(item_id="1", market="fr", title=title, url="u", price=10.0, currency="EUR")


def test_title_match_modes():
    assert not _filter().check(_l("Switch 1 V1 + carte sd")).accepted              # all words (default)
    assert _filter(title_match="any").check(_l("Switch 1 V1 + carte sd")).accepted
    assert not _filter(title_match="any").check(_l("Manette Xbox")).accepted
    assert _filter(title_match="off").check(_l("Manette Xbox")).accepted
    assert not _filter(title_match="off", exclude=["xbox"]).check(_l("Manette Xbox")).accepted  # exclusions kept


def test_title_match_round_trip_and_validation():
    s = Search.from_dict({"keywords": "x", "title_match": "any"})
    assert Search.from_dict(s.to_dict()).title_match == "any"
    assert "title_match" not in Search.from_dict({"keywords": "x"}).to_dict()
    with pytest.raises(Exception, match="title_match"):
        Search.from_dict({"keywords": "x", "title_match": "maybe"})
