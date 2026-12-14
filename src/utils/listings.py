import json
from urllib.request import Request, urlopen

import streamlit as st


# Match Yahoo Finance suffixes to OpenFIGI exchange codes, not to instrument names.
EXCHANGE_CODES = {
    "": "US",
    "PA": "FP",
    "AS": "NA",
    "MI": "IM",
    "DE": "GY",
    "F": "GF",
    "SG": "GS",
    "BR": "BB",
    "LS": "PL",
    "MC": "SM",
    "L": "LN",
    "SW": "SW",
    "VI": "AV",
    "ST": "SS",
    "CO": "DC",
    "HE": "FH",
    "OL": "NO",
    "WA": "PW",
    "TO": "CN",
    "AX": "AU",
    "NZ": "NZ",
    "HK": "HK",
    "T": "JT",
    "SI": "SP",
    "SA": "BZ",
    "MX": "MM",
}


def _map_listing(**lookup: str) -> list[dict]:
    request = Request(
        "https://api.openfigi.com/v3/mapping",
        data=json.dumps([lookup]).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=5) as response:
        results = json.load(response)
    if not isinstance(results, list) or not results:
        return []
    return results[0].get("data", [])


@st.cache_data(ttl=86400, show_spinner=False)
def get_alternate_listings(symbol: str, currency: str) -> list[str]:
    ticker, delimiter, suffix = symbol.rpartition(".")
    if not delimiter:
        ticker, suffix = symbol, ""
    exchange = EXCHANGE_CODES.get(suffix)
    if exchange is None:
        return []

    primary = _map_listing(idType="TICKER", idValue=ticker, exchCode=exchange)
    share_classes = {row.get("shareClassFIGI") for row in primary}
    if len(share_classes) != 1 or None in share_classes:
        return []
    share_class = share_classes.pop()
    alternatives = _map_listing(
        idType="ID_BB_GLOBAL_SHARE_CLASS_LEVEL", idValue=share_class, currency=currency
    )

    candidates = []
    for suffix, code in EXCHANGE_CODES.items():
        if code == exchange:
            continue
        for listing in alternatives:
            if listing.get("exchCode") == code and listing.get("shareClassFIGI") == share_class:
                ticker = listing["ticker"].replace("/", "-")
                candidate = f"{ticker}.{suffix}" if suffix else ticker
                if candidate not in candidates:
                    candidates.append(candidate)
    return candidates
