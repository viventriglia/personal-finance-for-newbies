import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp


MIN_TRADE_VALUE = 1.0
WHOLE_SHARE_DRIFT_TOLERANCE_PP = 0.1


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


def plan_whole_share_trades(
    positions: pd.DataFrame,
    level_col: str,
    target_weights: pd.Series,
    cash: float,
    fee: float,
    buy_tickers: list[str],
    sell_tickers: list[str],
    spend_full_budget: bool = False,
) -> pd.Series | None:
    """Suggest signed whole-share orders, or return None if the solve fails."""
    prices = positions["price"].to_numpy(dtype=float)
    weights = target_weights.to_numpy(dtype=float)
    membership = np.equal.outer(
        target_weights.index.to_numpy(), positions[level_col].to_numpy()
    ).astype(float)
    values = membership @ positions["current_value"].to_numpy(dtype=float)
    gaps = weights * (values.sum() + cash) - values
    target_buy_room = gaps.clip(min=0)
    buy_room = (
        np.full(len(weights), cash + values.sum())
        if spend_full_budget
        else target_buy_room
    )
    sell_room = (-gaps).clip(min=0)
    buy_limit = np.floor((membership.T @ buy_room) / prices + 1e-9)
    buy_limit *= positions["ticker"].isin(buy_tickers).to_numpy()
    sell_limit = np.minimum(
        np.floor(positions["shares"].to_numpy()),
        np.floor((membership.T @ sell_room) / prices + 1e-9),
    )
    sell_limit *= positions["ticker"].isin(sell_tickers).to_numpy()
    if not np.any(buy_limit + sell_limit):
        return pd.Series(0, index=positions.index, dtype=int)

    n_tickers, n_groups = len(prices), len(weights)
    # Variables are signed share quantities, per-ticker fee flags, group buy/sell
    # flags, and absolute euro deviations from target at the final invested value.
    n_variables = 2 * (n_tickers + n_groups)
    quantity, order, direction, deviation = np.split(
        np.eye(n_variables), [n_tickers, 2 * n_tickers, 2 * n_tickers + n_groups]
    )
    net_invested = prices @ quantity
    group_trade = (membership * prices) @ quantity
    drift = group_trade - np.outer(weights, net_invested)
    initial_drift = values - weights * values.sum()
    balance_error = deviation.sum(axis=0)
    constraints = [
        LinearConstraint(net_invested + fee * order.sum(axis=0), ub=cash),
        LinearConstraint(group_trade, lb=-sell_room, ub=buy_room),
        LinearConstraint(quantity - buy_limit[:, None] * order, ub=0),
        LinearConstraint(-quantity - sell_limit[:, None] * order, ub=0),
        # A group can buy or sell, so it cannot churn between its own holdings.
        LinearConstraint(
            quantity - buy_limit[:, None] * (membership.T @ direction), ub=0
        ),
        LinearConstraint(
            -quantity + sell_limit[:, None] * (membership.T @ direction), ub=sell_limit
        ),
        LinearConstraint(drift - deviation, ub=-initial_drift),
        LinearConstraint(-drift - deviation, ub=initial_drift),
    ]
    bounds = Bounds(
        lb=np.r_[-sell_limit, np.zeros(n_tickers + 2 * n_groups)],
        ub=np.r_[buy_limit, np.ones(n_tickers + n_groups), np.full(n_groups, np.inf)],
    )
    integrality = np.r_[np.ones(2 * n_tickers + n_groups), np.zeros(n_groups)]

    def solve(objective, *extra_constraints):
        return milp(
            objective,
            integrality=integrality,
            bounds=bounds,
            constraints=[*constraints, *extra_constraints],
            options={"mip_rel_gap": 0.0, "time_limit": 2.0},
        )

    target_limits = LinearConstraint(group_trade, ub=target_buy_room)
    balanced = solve(balance_error, target_limits)
    if not balanced.success:
        return None
    result = solve(
        -net_invested,
        target_limits,
        LinearConstraint(balance_error, ub=balanced.fun + 1e-6),
    )
    if not result.success:
        return None

    if spend_full_budget:
        baseline_shares = result.x[:n_tickers].round()
        baseline_investment = prices @ baseline_shares
        baseline_value = values.sum() + baseline_investment
        baseline_drift = initial_drift + drift[:, :n_tickers] @ baseline_shares
        error_limit = (
            np.abs(baseline_drift).sum() / baseline_value
            + WHOLE_SHARE_DRIFT_TOLERANCE_PP / 100
        )
        # Sum of absolute weight deviations, using the candidate's final value.
        acceptable_drift = LinearConstraint(
            balance_error - error_limit * net_invested, ub=error_limit * values.sum()
        )
        extra_investment = solve(-net_invested, acceptable_drift)
        if not extra_investment.success:
            return None
        if -extra_investment.fun > baseline_investment + 1e-6:
            best_balance = solve(
                balance_error,
                acceptable_drift,
                LinearConstraint(net_invested, lb=-extra_investment.fun - 1e-6),
            )
            result = best_balance if best_balance.success else extra_investment

    shares = result.x[:n_tickers].round().astype(int)
    if prices @ shares + fee * np.count_nonzero(shares) > cash + 1e-7:
        return None
    return pd.Series(shares, index=positions.index)
