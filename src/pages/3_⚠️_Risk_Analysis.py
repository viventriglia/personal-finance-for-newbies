from math import isfinite

import streamlit as st

from utils.market import get_max_common_history, get_risk_free_rate_last_value
from utils.ui import (
    check_session_sidebar,
    ensure_data_is_loaded,
    show_historical_price_fallbacks,
    write_disclaimer,
)
from core.risk import (
    get_drawdown,
    get_max_dd,
    get_portfolio_relative_risk_contribution,
    sharpe_ratio,
    sortino_ratio,
    calmar_ratio,
)
from core.returns import get_period_returns, get_portfolio_return_series
from core.aggregation import get_wealth_history
from utils.plot import plot_drawdown, plot_horizontal_bar
from utils.var import (
    GLOBAL_STREAMLIT_STYLE,
    PLT_CONFIG_NO_LOGO,
    FAVICON,
    DICT_GROUPBY_LEVELS,
    DICT_FREQ_RESAMPLE,
    PLT_CONFIG,
)

st.set_page_config(
    page_title="PFN | Risk Analysis",
    page_icon=str(FAVICON),
    layout="wide",
    initial_sidebar_state="auto",
)

st.markdown(GLOBAL_STREAMLIT_STYLE, unsafe_allow_html=True)

check_session_sidebar()
ensure_data_is_loaded()

df_transactions = st.session_state["data"]
df_registry = st.session_state["dimensions"]

if df_transactions.empty:
    st.warning(
        "⚠️ Your portfolio is empty! To see these analytics, you first need to add some investments."
    )
    st.page_link(
        "pages/4_📝_Transactions_&_Assets.py",
        label="Add your first transaction",
        icon="✍🏻",
    )
    st.stop()

df_n_shares = (
    df_transactions.groupby("ticker_yf")
    .agg(n_shares=("shares", "sum"))
    .sort_values("n_shares", ascending=False)
)
shares = df_n_shares.loc[df_n_shares["n_shares"].ne(0), "n_shares"]
if shares.empty:
    st.warning("Your portfolio has no open positions to analyse.")
    st.stop()

df_wealth = get_wealth_history(df_transactions)
transaction_dates = df_transactions.loc[
    df_transactions["ticker_yf"].isin(shares.index), "transaction_date"
].dt.normalize()
analysis_dates = df_wealth.index[
    df_wealth["is_pricing_day"] | df_wealth.index.isin(transaction_dates)
]
if len(analysis_dates) < 2:
    st.warning("There is not enough history to analyse this portfolio.")
    st.stop()

valuations = df_wealth["ap_daily_value"]
priced_dates = analysis_dates[valuations.loc[analysis_dates].notna()]
default_range = [analysis_dates[0], analysis_dates[-1]]
if len(priced_dates):
    last_priced_date = priced_dates[-1]
    missing_valuations = valuations.loc[:last_priced_date].isna()
    if missing_valuations.any():
        last_gap = missing_valuations[missing_valuations].index[-1]
        priced_dates = priced_dates[priced_dates > last_gap]
    default_range = [priced_dates[0], last_priced_date]

st.markdown("## Global settings")

col_l_up, col_r_up = st.columns([1, 1], gap="small")

level = col_l_up.radio(
    label="Aggregate by:",
    options=["Macro Asset Classes", "Asset Classes", "Tickers"],
    horizontal=True,
    index=2,
    key="level",
    help="Choose how to aggregate data for analysis: Tickers provides the most granular view, while Macro Asset Classes aggregates at the highest level",
)
freq = col_r_up.radio(
    label="Frequency of returns:",
    options=["Month", "Week", "Day"],
    horizontal=True,
    index=2,
    key="freq",
)

st.markdown("<br>", unsafe_allow_html=True)
col_l_mid, col_c_mid, col_r_mid = st.columns([0.3, 1, 0.3], gap="small")

first_day, last_day = col_c_mid.select_slider(
    "Select a time slice:",
    options=analysis_dates,
    value=default_range,
    format_func=lambda value: str(value)[:10],
    help="Starts with the latest continuous stretch of complete valuations when available.",
    label_visibility="collapsed",
)

st.markdown("***")

st.markdown("## Portfolio Risk-Adjusted Performance")
st.caption("Portfolio metrics use the history of positions currently open.")
show_historical_price_fallbacks(df_wealth.attrs.get("historical_fallbacks", {}))

# 1. Impostazione del Risk Free Rate Dinamico
default_rf = get_risk_free_rate_last_value(decimal=False)

col_rf, col_info = st.columns([1, 2])
rf_input_pct = col_rf.number_input(
    "Risk-Free Rate (%)",
    min_value=-100.0,
    value=default_rf,
    step=0.1,
    help=(
        "Defaults to the latest ECB short-term rate (€STR), or 2.0% if it is "
        "unavailable. You can enter a different rate."
    ),
)
rf_decimal = rf_input_pct / 100

MULTIPLIERS = {"Day": 252, "Week": 52, "Month": 12}
periods_per_yr = MULTIPLIERS[freq]

pf_returns = get_portfolio_return_series(
    df_wealth, period=DICT_FREQ_RESAMPLE[freq], first_day=first_day, last_day=last_day
).dropna()

days_without_valuation = int(valuations.loc[first_day:last_day].isna().sum())
if days_without_valuation:
    st.warning(
        f"The selected range has {days_without_valuation:,} days without a complete "
        "valuation. Ratios use the returns that could be calculated."
    )

if not pf_returns.empty:
    frequency_label = {"Day": "daily", "Week": "weekly", "Month": "monthly"}[freq]
    negative_count = int(pf_returns.lt(0).sum())
    st.caption(
        f"Annualized estimates from {len(pf_returns):,} {frequency_label} returns. "
        f"{negative_count:,} were negative."
    )

sharpe = sharpe_ratio(pf_returns, periods_per_yr, rf_decimal)
sortino = sortino_ratio(pf_returns, periods_per_yr, rf_decimal)
calmar = calmar_ratio(pf_returns, periods_per_yr)

# 4. Visualizzazione
col_s, col_so, col_c = st.columns(3)
col_s.metric(
    "Sharpe Ratio",
    f"{sharpe:.2f}" if isfinite(sharpe) else None,
    help="Measures excess return per unit of total risk (volatility).",
)
col_so.metric(
    "Sortino Ratio",
    f"{sortino:.2f}" if isfinite(sortino) else None,
    help="Divides annualized excess return by the annualized standard deviation of negative returns.",
)
col_c.metric(
    "Calmar Ratio",
    f"{calmar:.2f}" if isfinite(calmar) else None,
    help="Ratio of annualised return to maximum drawdown.",
)

st.markdown("***")

start_dates = df_transactions.groupby("ticker_yf")["transaction_date"].min().to_dict()
df_common_history = get_max_common_history(shares.index.to_list(), start_dates).ffill()
selected_prices = df_common_history.loc[first_day:last_day]
if len(selected_prices) < 2 or selected_prices.isna().all().any():
    st.warning("There is not enough price history to analyse all open positions.")
    st.stop()

st.markdown(f"## Drawdown in {freq.lower().replace('day','dai')}ly returns")
if level != "Tickers":
    st.caption("Class returns use a basket with today’s share quantities.")

df_rets = get_period_returns(
    df=selected_prices,
    df_registry=df_registry,
    shares=shares,
    period=DICT_FREQ_RESAMPLE[freq],
    level=DICT_GROUPBY_LEVELS[level],
)
default_objs = df_rets.columns.to_list()

cols = st.multiselect(
    f"Choose the {level.lower()} to display:",
    options=default_objs,
    default=default_objs[0],
    key="sel_lev_3",
)

if freq == "Day":
    window = st.radio(
        "Specify a rolling time window:",
        options=[
            "No window (whole time span)",
            "1 month (21 days)",
            "3 months (63 days)",
        ],
        horizontal=True,
    )
    if window == "No window (whole time span)":
        df_dd = get_drawdown(df_rets[cols])
    elif window == "3 months (63 days)":
        df_dd = df_rets[cols].rolling(window=63).apply(get_max_dd)
    elif window == "1 month (21 days)":
        df_dd = df_rets[cols].rolling(window=21).apply(get_max_dd)
else:
    df_dd = get_drawdown(df_rets[cols])

fig = plot_drawdown(df=df_dd)
st.plotly_chart(fig, use_container_width=True, config=PLT_CONFIG)

st.markdown("***")

st.markdown("## Relative risk contribution")
st.caption("Uses today’s share quantities valued at the end of the selected date range. Class figures sum the contributions of their holdings.")

st.markdown(
    """
The <b>relative risk contribution</b> $\widetilde{\mathcal{R}}_i$ from the $i$-th
asset (or asset class) is the ratio of its risk contribution $\mathcal{R}_i$ to the
total portfolio risk $\sigma$,
""",
    unsafe_allow_html=True,
)
st.latex(
    r"""
    \widetilde{\mathcal{R}}_i \overset{\underset{\mathrm{def}}{}}{=}
    \frac{\mathcal{R}_i}{\sigma} = \frac{1}{\sigma}
    \left(w_i \frac{\partial \sigma}{\partial w_i} \right) =
    \frac{w_i (\Sigma \mathrm{w})^i}{\mathrm{w^T \Sigma w}},
    \text{ so that } \sum_{i=1}^n \widetilde{\mathcal{R}}_i = 1.
    """
)
st.markdown(
    r"""
    In the above definition:
    - $\Sigma\in\mathbb{R}^{n \times n}$ is the portfolio return covariance matrix;
    - $\mathrm{w}\in\mathbb{R}^n$ are the portfolio weights;
    - $\mathcal{R}_i$ can be interpreted as the weighted marginal
    risk contribution of the $i$-th asset: it measures the sensitivity of portfolio
    risk to the $i$-th asset weight.
    
    Understanding relative risk contributions $\widetilde{\mathcal{R}}_i$ proves
    useful for portfolio <b>risk accounting and management</b>. This is a kind of
    dual representation, framed in the "risk space" (top chart) instead of the
    "weight space" (bottom chart).
    """,
    unsafe_allow_html=True,
)

order_by = st.radio(
    "Sort bars by:",
    options=[
        "Relative risk contribution",
        "Portfolio weight",
    ],
    horizontal=True,
)

order_by = (
    "pf_weight" if order_by == "Portfolio weight" else "relative_risk_contribution"
)

df_rrc = get_portfolio_relative_risk_contribution(
    df_prices=selected_prices,
    df_shares=df_n_shares,
    df_registry=df_registry,
    level=DICT_GROUPBY_LEVELS[level],
).sort_values(by=order_by, ascending=False)

fig = plot_horizontal_bar(
    df=df_rrc,
    field_to_plot="relative_risk_contribution",
    xaxis_title="Relative risk contribution",
)
st.plotly_chart(fig, use_container_width=True, config=PLT_CONFIG_NO_LOGO)

fig = plot_horizontal_bar(
    df=df_rrc, field_to_plot="pf_weight", xaxis_title="Portfolio weight"
)
st.plotly_chart(fig, use_container_width=True, config=PLT_CONFIG_NO_LOGO)

write_disclaimer()
