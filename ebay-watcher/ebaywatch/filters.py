"""Client-side filtering of listings (in addition to eBay's own filters)."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Config, Search
from .models import Listing
from .matching import exclusion_group, normalize_title, parse_query


@dataclass(slots=True, frozen=True)
class FilterDecision:
    accepted: bool
    reason: str = ""


class ListingFilter:
    """Pre-computes the normalised terms of one search for fast matching."""

    def __init__(self, search: Search, config: Config) -> None:
        self.search = search
        self.config = config
        mode = search.title_match
        if mode == "default":
            mode = "all" if config.general.strict_title_match else "off"
        self.mode = mode
        parsed = parse_query(search.keywords)
        self.required = parsed.required
        self.excluded = parsed.excluded + [g for g in (exclusion_group(w) for w in search.exclude if w.strip()) if g]

    def check(self, listing: Listing) -> FilterDecision:
        title = normalize_title(listing.title)
        for group in self.excluded:
            if group.matches(title):
                return FilterDecision(False, f"mot exclu « {group.label} »")
        if self.required and self.mode == "all":
            for group in self.required:
                if not group.matches(title):
                    return FilterDecision(False, f"mot-clé « {group.label} » absent du titre")
        elif self.required and self.mode == "any":
            if not any(group.matches(title) for group in self.required):
                return FilterDecision(False, "aucun mot-clé dans le titre")
        if listing.price is not None and (self.search.min_price or self.search.max_price):
            price = self.config.convert(listing.price, listing.currency or self.search.currency, self.search.currency)
            if self.search.min_price is not None and price < self.search.min_price:
                return FilterDecision(False, f"prix {price:.2f} < min")
            if self.search.max_price is not None and price > self.search.max_price:
                return FilterDecision(False, f"prix {price:.2f} > max")
        return FilterDecision(True)
