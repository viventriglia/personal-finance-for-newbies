from datetime import datetime, timedelta, timezone
from math import isfinite

import streamlit as st
import yfinance as yf
import pandas as pd
from yfinance.exceptions import YFException

from utils.listings import get_alternate_listings
from utils.var import CACHE_EXPIRE_SECONDS


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_last_closing_price(ticker_list: list[str]) -> pd.DataFrame:
    df_last_closing = pd.DataFrame(
        columns=["ticker_yf", "last_closing_date", "price"],
        index=range(len(ticker_list)),
    )
    for i, ticker_ in zip(range(len(ticker_list)), ticker_list):
        closing_date_ = None
        try:
            ticker_data = yf.Ticker(ticker_)
            closing_date_ = (
                ticker_data.history(
                    period="1d",
                    interval="1d",
                )["Close"]
                .reset_index()
                .values.tolist()
            )
            if not closing_date_:
                raise ValueError(f"Empty history for {ticker_}")
            df_last_closing.iloc[i] = [ticker_] + closing_date_[0]
        except Exception:
            try:
                closing_date_ = get_last_closing_price_from_api(ticker=ticker_)
                df_last_closing.iloc[i] = [ticker_] + closing_date_[0]
            except Exception:
                st.error(
                    f"{ticker_}: latest data not available. Please check your internet connection or try again later",
                    icon="😔",
                )

    df_last_closing["last_closing_date"] = (
        df_last_closing["last_closing_date"].astype(str).str.slice(0, 10)
    )

    return df_last_closing


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_last_closing_price_from_api(ticker: str, days_of_delay: int = 5) -> list:
    today = datetime.now(timezone.utc)
    delayed = today - timedelta(days=days_of_delay)

    period1 = int(delayed.timestamp())
    period2 = int(today.timestamp())

    link = f"https://query1.finance.yahoo.com/v7/finance/download/{ticker}?period1={period1}&period2={period2}&interval=1d&events=history&includeAdjustedClose=true"

    try:
        closing_date = pd.read_csv(link, usecols=["Date", "Adj Close"]).rename(
            {"Adj Close": "Close"}
        )
        closing_date["Date"] = pd.to_datetime(closing_date["Date"])
        closing_date = closing_date.head(1).values.tolist()
    except Exception:
        closing_date = None

    return closing_date


def _get_yahoo_closes(ticker: yf.Ticker) -> pd.Series:
    try:
        history = ticker.history(period="max", interval="1d")
    except (OSError, YFException):
        history = pd.DataFrame()
    if history.empty:
        return pd.Series(index=pd.DatetimeIndex([]), dtype=float, name=ticker.ticker)
    closes = history["Close"].rename(ticker.ticker)
    dates = pd.DatetimeIndex(closes.index).tz_localize(None)
    return closes.set_axis(dates.normalize()).sort_index()


def _get_yahoo_currency(ticker: yf.Ticker) -> str | None:
    try:
        return ticker.history_metadata.get("currency")
    except (OSError, YFException):
        return None


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def _get_ticker_history(symbol: str, start_date: pd.Timestamp | None) -> pd.Series:
    ticker = yf.Ticker(symbol)
    primary = _get_yahoo_closes(ticker)
    first_quote = primary.first_valid_index()
    if first_quote is not None and (start_date is None or first_quote <= start_date):
        return primary

    currency = _get_yahoo_currency(ticker)
    if not currency:
        return primary

    try:
        alternatives = get_alternate_listings(symbol, currency)
    except (OSError, ValueError):
        return primary

    best_history = pd.Series(dtype=float)
    for alternate in alternatives:
        listing = yf.Ticker(alternate)
        closes = _get_yahoo_closes(listing)
        closes = closes.loc[closes.gt(0) & closes.map(isfinite)]
        if closes.empty or _get_yahoo_currency(listing) != currency:
            continue
        if first_quote is not None:
            if closes.index[-1] < first_quote:
                continue
            closes = closes.loc[closes.index < first_quote]
        if closes.empty:
            continue
        if best_history.empty or closes.index[0] < best_history.index[0]:
            best_history = closes
        if start_date is None or best_history.index[0] <= start_date:
            break

    if best_history.empty:
        return primary
    closes = primary.combine_first(best_history).rename(symbol)
    closes.attrs["historical_fallback"] = best_history.name
    return closes


def get_full_price_history(
    ticker_list: list[str], start_dates: dict[str, pd.Timestamp] | None = None
) -> dict[str, pd.Series]:
    start_dates = start_dates or {}
    return {
        symbol: _get_ticker_history(symbol, start_dates.get(symbol))
        for symbol in ticker_list
    }


def historical_price_fallbacks(histories: dict[str, pd.Series]) -> dict[str, str]:
    return {
        ticker: closes.attrs["historical_fallback"]
        for ticker, closes in histories.items()
        if "historical_fallback" in closes.attrs
    }


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_max_common_history(
    ticker_list: list[str], start_dates: dict[str, pd.Timestamp] | None = None
) -> pd.DataFrame:
    full_history = get_full_price_history(ticker_list, start_dates)
    df_full_history = pd.concat(
        [full_history[t_] for t_ in ticker_list],
        axis=1,
    )
    first_valid_dates = df_full_history.apply(pd.Series.first_valid_index).dropna()
    if first_valid_dates.empty:
        return df_full_history.iloc[:0]
    common_history = df_full_history.loc[first_valid_dates.max():]
    common_history.attrs["historical_fallbacks"] = historical_price_fallbacks(full_history)
    return common_history


@st.cache_data(ttl=10 * CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_risk_free_rate_last_value(decimal: bool = False) -> float:
    try:
        df_ecb = pd.read_html(
            io="https://www.ecb.europa.eu/stats/financial_markets_and_interest_rates/euro_short-term_rate/html/index.en.html"
        )[0]
        risk_free_rate = float(df_ecb.iloc[0, 1])
        if not isfinite(risk_free_rate):
            raise ValueError("Missing ECB rate")
    except Exception:
        risk_free_rate = 2.0
    if decimal:
        risk_free_rate = risk_free_rate / 100
    return risk_free_rate


@st.cache_data(ttl=10 * CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_risk_free_rate_history(decimal: bool = False) -> pd.DataFrame:
    euro_str_link = "https://sdw.ecb.europa.eu/quickviewexport.do?SERIES_KEY=438.EST.B.EU000A2X2A25.WT&type=csv"
    try:
        df_ecb = (
            pd.read_csv(
                euro_str_link,
                sep=",",
                skiprows=5,
                index_col=0,
            )
            .drop(columns="obs. status")
            .rename(columns={"Unnamed: 1": "euro_str"})
        ).sort_index()
    except Exception:
        df_ecb = pd.DataFrame()
    if decimal:
        df_ecb["euro_str"] = df_ecb["euro_str"].div(100)
    return df_ecb
