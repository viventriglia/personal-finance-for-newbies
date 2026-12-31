import numpy as np
import pandas as pd


MIN_TRADE_VALUE = 1.0


def round_target_weights(weights: pd.Series) -> pd.Series:
    """Round default weights to tenths while preserving a total of 100%."""
    tenths = weights * 10
    rounded = np.floor(tenths)
    remaining = round(1000 - rounded.sum())
    largest_remainders = (tenths - rounded).nlargest(remaining).index
    rounded.loc[largest_remainders] += 1
    return rounded / 10


def plan_cash_trades(
    positions: pd.DataFrame,
    level_col: str,
    target_weights: pd.Series,
    cash: float,
    fee: float,
    buy_tickers: list[str],
    sell_tickers: list[str],
    spend_full_budget: bool = False,
) -> pd.Series:
    """Return signed order amounts per ticker for the selected target groups."""
    values = positions["current_value"]
    groups = positions[level_col]
    current_by_group = values.groupby(groups).sum()
    gaps = target_weights * (values.sum() + cash) - current_by_group

    # Split class orders among eligible tickers by their current position values.
    sell_values = values.where(positions["ticker"].isin(sell_tickers), 0.0)
    sell_capacity = sell_values.groupby(groups).transform("sum")
    sell_gap = groups.map(-gaps).clip(lower=0)
    sales = sell_values.mul(
        sell_gap.div(sell_capacity).where(sell_capacity.gt(0), 0).clip(upper=1)
    )
    sales = sales.where(sales.ge(MIN_TRADE_VALUE) & sales.gt(fee), 0.0)
    available_cash = cash + sales.sum() - fee * sales.gt(0).sum()

    buy_values = values.where(positions["ticker"].isin(buy_tickers), 0.0)
    buy_capacity = buy_values.groupby(groups).transform("sum")
    buy_gap = groups.map(gaps).clip(lower=0)
    purchases = buy_values.div(buy_capacity.where(buy_capacity.gt(0))).mul(buy_gap)
    if spend_full_budget:
        purchases = purchases[purchases.gt(0)]
        if purchases.empty:
            purchases = buy_values[buy_values.gt(0) & sales.eq(0)]
    else:
        purchases = purchases[purchases.ge(MIN_TRADE_VALUE)]
    purchases = purchases.sort_values(ascending=False)

    # Reserve fees and share the remaining budget in proportion to the gaps.
    # Drop the smallest orders first when scaling would make a trade too small.
    while not purchases.empty:
        scale = (available_cash - fee * len(purchases)) / purchases.sum()
        if not spend_full_budget:
            scale = min(1.0, scale)
        if purchases.iloc[-1] * scale >= MIN_TRADE_VALUE:
            purchases = purchases * scale
            break
        purchases = purchases.iloc[:-1]

    return purchases.reindex(positions.index, fill_value=0.0) - sales
