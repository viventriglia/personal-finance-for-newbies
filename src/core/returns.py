from datetime import datetime
from typing import Literal

import streamlit as st
import pandas as pd
import numpy as np
from scipy.optimize import brentq

from utils.var import CACHE_EXPIRE_SECONDS


@st.cache_data(ttl=10 * CACHE_EXPIRE_SECONDS, show_spinner=False)
def xirr(
    df_transactions: pd.DataFrame, pf_current_value: float, consider_fees: bool
) -> float | None:
    """Extended Internal Rate of Return (XIRR).

    Solves for the annualised rate `r` such that:
        Σ [ CF_i / (1 + r)^(t_i / 365) ] = 0

    Parameters
    ----------
    cashflows : pd.Series
        Series indexed by datetime with cash-flow values.
        Negative values = investments (money out).
        The *last* entry should be the current portfolio value (money in).

    Returns
    -------
    float | None
        Annualised XIRR as a decimal (e.g. 0.12 = 12%), or None if
        the solver fails to converge.
    """
    # Build cashflows for XIRR
    cf_groupby = df_transactions.groupby("transaction_date")
    cf_amounts = -cf_groupby["ap_amount"].sum()
    if consider_fees:
        cf_fees = cf_groupby["fees"].sum()
        cf_amounts = cf_amounts.sub(cf_fees, fill_value=0)
    cf_amounts.index = pd.to_datetime(cf_amounts.index)
    final_cf = pd.Series(
        [pf_current_value], index=[pd.Timestamp(datetime.now().date())]
    )
    cashflows = pd.concat([cf_amounts, final_cf]).sort_index()

    if cashflows.empty or cashflows.shape[0] < 2:
        return None

    # Normalise dates to days from the first cash flow
    dates = cashflows.index
    t0 = dates[0]
    days = pd.Series([(d - t0).days for d in dates], index=dates, dtype=float)

    def npv(r: float) -> float:
        return (cashflows / (1 + r) ** (days / 365)).sum()

    try:
        return brentq(npv, a=-0.999, b=100.0, xtol=1e-8, maxiter=1000)
    except Exception:
        return None


@st.cache_data(ttl=10 * CACHE_EXPIRE_SECONDS, show_spinner=False)
def twr(df_wealth: pd.DataFrame) -> float | None:
    """Annualised Time-Weighted Return (TWR).

    Links holding-period returns (HPR) between each cash-flow event so
    that the result is insensitive to the timing or size of deposits.
    This makes it directly comparable to benchmark indices.

    Parameters
    ----------
    df_wealth : pd.DataFrame
        Output of `get_wealth_history()` — must contain columns
        ``ap_daily_value`` and ``ap_cum_spent``.

    Returns
    -------
    float | None
        Annualised TWR as a decimal, or None if not enough data.
    """
    daily_returns = get_portfolio_return_series(df_wealth)
    start = df_wealth["ap_daily_value"].first_valid_index()
    end = daily_returns.last_valid_index()
    if start is None or end is None or end <= start:
        return None

    cumulative_growth = (1 + daily_returns).prod()
    return cumulative_growth ** (365 / (end - start).days) - 1


def _get_analysis_values(
    prices: pd.DataFrame,
    registry: pd.DataFrame,
    shares: pd.Series,
    level: Literal["ticker", "asset_class", "macro_asset_class"],
) -> pd.DataFrame:
    prices = prices.reindex(columns=shares.index).ffill()
    if level == "ticker":
        return prices

    positions = prices.mul(shares)
    classes = (
        registry.drop_duplicates("ticker_yf").set_index("ticker_yf")[level]
        .reindex(shares.index)
        .fillna("Unclassified")
    )
    return pd.DataFrame(
        {
            name: positions[members.index].sum(axis=1, min_count=len(members))
            for name, members in classes.groupby(classes, sort=False)
        },
        index=prices.index,
    )


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_period_returns(
    df: pd.DataFrame,
    df_registry: pd.DataFrame,
    shares: pd.Series,
    period: Literal["YE", "QE", "ME", "W", None],
    level: Literal["ticker", "asset_class", "macro_asset_class"],
) -> pd.DataFrame:
    values = _get_analysis_values(df, df_registry, shares, level)
    returns = values.div(values.shift().replace(0, np.nan)).sub(1).iloc[1:]
    if period is None:
        return returns
    return (1 + returns).resample(period).prod(min_count=1) - 1


def get_rolling_returns(
    df_prices: pd.DataFrame,
    df_registry: pd.DataFrame,
    shares: pd.Series,
    window: int,
    level: Literal["ticker", "asset_class", "macro_asset_class"],
) -> pd.DataFrame:
    values = _get_analysis_values(df_prices, df_registry, shares, level)
    return values.div(values.shift(window).replace(0, np.nan)) - 1


@st.cache_data(ttl=10 * CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_portfolio_return_series(
    df_wealth: pd.DataFrame,
    period: Literal["YE", "QE", "ME", "W", None] = None,
    *,
    first_day: pd.Timestamp | None = None,
    last_day: pd.Timestamp | None = None,
) -> pd.Series:
    """Calculate returns using closing valuations and end-of-day cash flows."""
    cash_flows = df_wealth["ap_cum_spent"].diff().fillna(df_wealth["ap_cum_spent"])
    values = df_wealth["ap_daily_value"]
    if "is_pricing_day" in df_wealth:
        dates = df_wealth["is_pricing_day"] | cash_flows.ne(0)
        values = values[dates]
        cash_flows = cash_flows[dates]

    previous_value = values.shift().replace(0, np.nan)
    returns = (values - cash_flows).div(previous_value).sub(1)
    returns = returns.loc[first_day:last_day].dropna()
    if period is None:
        return returns
    return (1 + returns).resample(period).prod(min_count=1) - 1
