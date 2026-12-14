"""Adzuna market coverage and salary units, independent of display preferences."""

import re

# Adzuna Jobs API country paths and their local salary currencies.
MARKETS = {
    "at": ("Austria", "EUR"),
    "au": ("Australia", "AUD"),
    "be": ("Belgium", "EUR"),
    "br": ("Brazil", "BRL"),
    "ca": ("Canada", "CAD"),
    "ch": ("Switzerland", "CHF"),
    "de": ("Germany", "EUR"),
    "es": ("Spain", "EUR"),
    "fr": ("France", "EUR"),
    "gb": ("United Kingdom", "GBP"),
    "in": ("India", "INR"),
    "it": ("Italy", "EUR"),
    "mx": ("Mexico", "MXN"),
    "nl": ("Netherlands", "EUR"),
    "nz": ("New Zealand", "NZD"),
    "pl": ("Poland", "PLN"),
    "sg": ("Singapore", "SGD"),
    "us": ("United States", "USD"),
    "za": ("South Africa", "ZAR"),
}
CURRENCIES = {code: currency for code, (_, currency) in MARKETS.items()}


def nationwide(location: str, country: str) -> bool:
    """Use the same definition of national scope at intake and at the API boundary."""
    return country in MARKETS and bool(
        re.fullmatch(
            r"(?:(?:pan|all|across|anywhere in)[\s-]*)?" + re.escape(MARKETS[country][0]),
            location.strip().rstrip(".!?"),
            re.IGNORECASE,
        )
    )
