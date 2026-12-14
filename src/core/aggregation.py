from datetime import datetime
from typing import Literal

import streamlit as st
import pandas as pd
import numpy as np

from utils.var import CACHE_EXPIRE_SECONDS
from utils.market import get_full_price_history, historical_price_fallbacks


@st.cache_data(ttl=CACHE_EXPIRE_SECONDS, show_spinner=False)
def aggregate_by_ticker(df: pd.DataFrame, in_pf_only: bool = False) -> pd.DataFrame:
    df_portfolio = (
        df.groupby("ticker_yf")
        .agg(
            shares=("shares", "sum"),
            ap_amount=("ap_amount", "sum"),
            fees=("fees", "sum"),
        )
        .reset_index()
        .sort_values(
            "shares",
            ascending=False,
        )
    )

    df_portfolio["is_in_pf"] = df_portfolio["shares"].ne(0)

    df_portfolio["dca"] = np.where(
        df_portfolio["is_in_pf"].eq(True),
        df_portfolio["ap_amount"].div(df_portfolio["shares"]),
        0,
    )

    if in_pf_only:
        df_portfolio = df_portfolio[df_portfolio["is_in_pf"].eq(True)]

    return df_portfolio.drop(columns="is_in_pf").reset_index(drop=True)


@st.cache_data(ttl=10 * CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_wealth_history(df_transactions: pd.DataFrame) -> pd.DataFrame:
    """Value the historical holdings of instruments still in the portfolio."""
    today = pd.Timestamp(datetime.now().date())
    transaction_days = pd.to_datetime(df_transactions["transaction_date"]).dt.normalize()
    transactions = df_transactions.assign(transaction_date=transaction_days)
    transactions = transactions[transactions["transaction_date"].le(today)]
    net_shares = transactions.groupby("ticker_yf", sort=False)["shares"].sum()
    ticker_list = net_shares.index[net_shares.ne(0)].to_list()
    transactions = transactions[transactions["ticker_yf"].isin(ticker_list)]
    if transactions.empty:
        return pd.DataFrame(
            columns=[
                "ap_daily_value",
                "ap_partial_daily_value",
                "diff_previous_day",
                "ap_cum_spent",
                "ap_cum_pnl",
                "is_pricing_day",
            ],
            index=pd.DatetimeIndex([]),
        )

    date_range = pd.date_range(transactions["transaction_date"].min(), today, freq="D")
    start_dates = transactions.groupby("ticker_yf")["transaction_date"].min().to_dict()
    histories = get_full_price_history(ticker_list, start_dates)
    quotes = pd.DataFrame(histories)
    prices = quotes.reindex(quotes.index.union(date_range)).sort_index().ffill()
    prices = prices.reindex(date_range)

    trades = transactions.groupby(["transaction_date", "ticker_yf"])["shares"].sum()
    holdings = trades.unstack(fill_value=0).reindex(date_range, fill_value=0).cumsum()
    cash_flows = transactions.groupby("transaction_date")["ap_amount"].sum()
    cumulative_spent = cash_flows.reindex(date_range, fill_value=0).cumsum()

    # Missing prices only affect days on which the instrument was held.
    held = holdings.ne(0)
    position_values = holdings.mul(prices).where(held, 0.0)
    portfolio_value = position_values.sum(axis=1, min_count=len(ticker_list))
    df_wealth = portfolio_value.to_frame("ap_daily_value")
    partially_priced = portfolio_value.isna() & (prices.notna() & held).any(axis=1)
    df_wealth["ap_partial_daily_value"] = position_values.sum(axis=1).where(
        partially_priced
    )
    df_wealth["diff_previous_day"] = portfolio_value.diff()
    df_wealth["ap_cum_spent"] = cumulative_spent
    df_wealth["ap_cum_pnl"] = portfolio_value - cumulative_spent
    df_wealth["is_pricing_day"] = (
        quotes.reindex(date_range).notna() & held
    ).any(axis=1)
    df_wealth.attrs["historical_fallbacks"] = historical_price_fallbacks(histories)
    return df_wealth


@st.cache_data(ttl=10 * CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_portfolio_pivot(
    df: pd.DataFrame,
    df_dimensions: pd.DataFrame,
    pf_actual_value: float,
    aggregation_level: Literal["ticker", "asset_class", "macro_asset_class"],
) -> pd.DataFrame:
    if aggregation_level == "ticker":
        groupby_keys = [
            "macro_asset_class",
            "asset_class",
            "ticker_yf",
            "name",
        ]
    elif aggregation_level == "asset_class":
        groupby_keys = [
            "macro_asset_class",
            "asset_class",
        ]
    elif aggregation_level == "macro_asset_class":
        groupby_keys = "macro_asset_class"
    df_pivot = (
        df.copy()
        .merge(df_dimensions, how="left", on="ticker_yf")
        .groupby(groupby_keys)["position_value"]
        .sum()
        .reset_index()
    )
    df_pivot["weight_pf"] = 100 * df_pivot["position_value"].div(pf_actual_value)
    df_pivot["position_value"] = df_pivot["position_value"]
    return df_pivot


@st.cache_data(ttl=10 * CACHE_EXPIRE_SECONDS, show_spinner=False)
def get_pnl_by_asset_class(
    df: pd.DataFrame,
    df_dimensions: pd.DataFrame,
    group_by: Literal["asset_class", "macro_asset_class"],
) -> pd.DataFrame:
    df_pnl = df.merge(df_dimensions, how="left", on="ticker_yf")
    df_pnl["pnl"] = ((df_pnl["price"] - df_pnl["dca"]) * df_pnl["shares"]).astype(float)
    df_pnl = df_pnl.groupby(group_by)["pnl"].sum().reset_index().sort_values([group_by])
    return df_pnl


def format_actions(
    df: pd.DataFrame, is_ticker: bool, level_col: str, level_ui: str
) -> pd.DataFrame:
    df["Action"] = np.where(
        df["delta_value"] > 0,
        "BUY 🟢",
        np.where(df["delta_value"] < 0, "SELL 🔴", "HOLD ⚪"),
    )

    df["weight_diff"] = (df["target_weight"] * 100) - df["current_weight"]

    cols_to_show = [
        level_col,
        "Action",
        "delta_value",
        "weight_diff",
    ]

    if is_ticker:
        cols_to_show.insert(1, "asset_class")
        df["delta_shares"] = df["delta_value"] / df["price"]
        cols_to_show.append("delta_shares")

    res_df = df[cols_to_show].copy()
    res_df.insert(0, "Execute", True)

    rename_dict = {
        level_col: level_ui,
        "delta_value": "Amount to Trade (€)",
        "weight_diff": "Difference in Weight (%)",
        "delta_shares": "Shares to Trade (Approx.)",
    }
    if is_ticker:
        rename_dict["asset_class"] = "Asset Class"
    return res_df.rename(columns=rename_dict).sort_values(
        "Amount to Trade (€)", ascending=False
    )
