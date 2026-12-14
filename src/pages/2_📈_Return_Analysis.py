import streamlit as st

from utils.market import get_max_common_history
from core.returns import get_period_returns, get_rolling_returns
from utils.ui import (
    check_session_sidebar,
    ensure_data_is_loaded,
    show_historical_price_fallbacks,
    write_disclaimer,
)
from utils.plot import plot_correlation_map, plot_returns, plot_rolling_returns
from utils.var import (
    GLOBAL_STREAMLIT_STYLE,
    PLT_CONFIG_NO_LOGO,
    FAVICON,
    DICT_GROUPBY_LEVELS,
    DICT_FREQ_RESAMPLE,
    PLT_CONFIG,
)

st.set_page_config(
    page_title="PFN | Return Analysis",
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

start_dates = df_transactions.groupby("ticker_yf")["transaction_date"].min().to_dict()
df_common_history = get_max_common_history(shares.index.to_list(), start_dates).ffill()
first_transaction = df_transactions["transaction_date"].min()
available_dates = df_common_history.loc[first_transaction:].index
if len(available_dates) < 2 or df_common_history.isna().all().any():
    st.warning("There is not enough price history to analyse all open positions.")
    st.stop()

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
    options=df_common_history.index,
    value=[available_dates[0], available_dates[-1]],
    format_func=lambda value: str(value)[:10],
    label_visibility="collapsed",
)

st.markdown("***")

if level != "Tickers":
    st.caption("Class returns use a basket with today’s share quantities.")

selected_prices = df_common_history.loc[first_day:last_day]
if len(selected_prices) < 2:
    st.info("Select at least two quote dates to calculate returns.")
    st.stop()

st.markdown(f"## Correlation of {freq.lower().replace('day','dai')}ly returns")

enhance_corr = st.radio(
    "Kind of correlation to highlight:",
    options=["Positive", "Null", "Negative"],
    index=1,
    horizontal=True,
)

df_rets = get_period_returns(
    df=selected_prices,
    df_registry=df_registry,
    shares=shares,
    period=DICT_FREQ_RESAMPLE[freq],
    level=DICT_GROUPBY_LEVELS[level],
)

fig = plot_correlation_map(
    df=df_rets.corr(),
    enhance_correlation=enhance_corr.lower(),
)
show_historical_price_fallbacks(df_common_history.attrs.get("historical_fallbacks", {}))
st.plotly_chart(fig, use_container_width=True, config=PLT_CONFIG_NO_LOGO)

st.markdown("***")

st.markdown(f"## Distribution of {freq.lower().replace('day','dai')}ly returns")

default_objs = df_rets.columns.to_list()
cols = st.multiselect(
    f"Choose the {level.lower()} to display:",
    options=default_objs,
    default=default_objs[0],
    key="sel_lev_1",
)

annotation_list = [
    f"<b>{col_}</b> ⟶ excess kurtosis: {df_rets[col_].kurtosis().round(1)}, skewness: {df_rets[col_].skew().round(1)}"
    for col_ in cols
]

fig = plot_returns(df=df_rets[cols], annotation_text="<br>".join(annotation_list))
st.plotly_chart(fig, use_container_width=True, config=PLT_CONFIG)

st.markdown("***")

st.markdown("## Rolling returns")

col_l_lw, col_r_lw = st.columns([1.3, 1], gap="large")

cols = col_l_lw.multiselect(
    f"Choose the {level.lower()} to display:",
    options=default_objs,
    default=default_objs[0],
    key="sel_lev_2",
)

max_window = len(selected_prices) - 1
window = 1
if max_window > 1:
    window = col_r_lw.slider(
        "Choose a rolling window:",
        min_value=1,
        max_value=max_window,
        value=min(30, max_window),
    )

df_roll_ret = get_rolling_returns(
    df_prices=selected_prices,
    df_registry=df_registry,
    shares=shares,
    level=DICT_GROUPBY_LEVELS[level],
    window=window,
)[cols]

fig = plot_rolling_returns(df_roll_ret, window)
st.plotly_chart(fig, use_container_width=True, config=PLT_CONFIG)
# TODO add start and end period in hover

write_disclaimer()
