from typing import Literal

import streamlit as st
import pandas as pd
import numpy as np

from utils.var import CACHE_EXPIRE_SECONDS, TRADING_DAYS_YEAR


def period_risk_free_rate(annual_rate: float, periods_per_year: int) -> float:
    return (1 + annual_rate) ** (1 / periods_per_year) - 1


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def sharpe_ratio(
    returns: pd.Series, trading_days: int = 252, risk_free_rate: float = 0.0
) -> float:
    excess = returns - period_risk_free_rate(risk_free_rate, trading_days)
    std = excess.std()
    if std == 0:
        return np.nan
    return excess.mean() / std * np.sqrt(trading_days)


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def sortino_ratio(
    returns: pd.Series, trading_days: int = 252, risk_free_rate: float = 0.0
) -> float:
    excess = returns.dropna() - period_risk_free_rate(risk_free_rate, trading_days)
    if len(excess) < 2:
        return np.nan
    downside_deviation = np.sqrt(excess.clip(upper=0).pow(2).mean())
    if downside_deviation == 0:
        return np.nan
    return excess.mean() / downside_deviation * np.sqrt(trading_days)


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def calmar_ratio(
    returns: pd.Series,
    trading_days: int = 252,
) -> float:
    annualised_ret = returns.mean() * trading_days
    max_dd = get_max_dd(returns)
    if max_dd == 0:
        return np.nan
    return (annualised_ret) / abs(max_dd)


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_drawdown(df: pd.DataFrame) -> pd.DataFrame:
    df = df.fillna(0.0)
    cumulative_rets = (df + 1).cumprod()
    running_max = cumulative_rets.cummax()
    return (cumulative_rets - running_max).div(running_max)


def get_max_dd(df: pd.DataFrame) -> float:
    return get_drawdown(df).min()


def get_portfolio_variance(
    weights: pd.Series, returns: pd.DataFrame, trading_days=TRADING_DAYS_YEAR
) -> float:
    return trading_days * np.dot(weights.T, np.dot(returns.cov(), weights))


def get_relative_risk_contributions(
    weights: pd.Series, returns: pd.DataFrame
) -> pd.Series:
    covariance = returns.cov().reindex(index=weights.index, columns=weights.index)
    contributions = weights * covariance.dot(weights)
    variance = contributions.sum(min_count=len(weights))
    if not np.isfinite(variance) or variance <= 0:
        return contributions * np.nan
    return contributions / variance


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_portfolio_relative_risk_contribution(
    df_prices: pd.DataFrame,
    df_shares: pd.DataFrame,
    df_registry: pd.DataFrame,
    level: Literal["ticker", "asset_class", "macro_asset_class"],
) -> pd.DataFrame:
    prices = df_prices.ffill()
    log_returns = np.log(prices.div(prices.shift()))
    shares = df_shares.squeeze("columns").reindex(prices.columns)
    position_values = prices.iloc[-1].mul(shares)
    total_value = position_values.sum(min_count=len(position_values))
    weights = position_values.div(total_value if total_value else np.nan)

    df = pd.DataFrame(
        {
            "relative_risk_contribution": get_relative_risk_contributions(
                weights, log_returns
            ),
            "pf_weight": weights,
        }
    )
    if level != "ticker":
        classes = (
            df_registry.drop_duplicates("ticker_yf").set_index("ticker_yf")[level]
            .reindex(df.index)
            .fillna("Unclassified")
        )
        df = df.groupby(classes, sort=False).sum(min_count=1)

    return df
