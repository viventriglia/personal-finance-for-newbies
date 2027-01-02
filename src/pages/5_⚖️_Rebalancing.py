import streamlit as st
import pandas as pd
import numpy as np
from pydantic import ValidationError

from utils.var import (
    GLOBAL_STREAMLIT_STYLE,
    FAVICON,
    DICT_GROUPBY_LEVELS,
)
from utils.ui import (
    write_disclaimer,
    check_session_sidebar,
    ensure_data_is_loaded,
    display_rebalance_simulation,
    edit_standard_rebalance_trades,
)
from core.aggregation import aggregate_by_ticker
from core.rebalancing import (
    MIN_TRADE_VALUE,
    WHOLE_SHARE_DRIFT_TOLERANCE_PP,
    plan_cash_trades,
    plan_whole_share_trades,
    round_target_weights,
)
from utils.market import get_last_closing_price
from database.fetch import get_user_target_weights, save_user_target_weights
from database.models import TargetWeightModel

st.set_page_config(
    page_title="PFN | Rebalancing",
    page_icon=str(FAVICON),
    layout="wide",
    initial_sidebar_state="auto",
)

st.markdown(GLOBAL_STREAMLIT_STYLE, unsafe_allow_html=True)

check_session_sidebar()
ensure_data_is_loaded()

df_transactions = st.session_state.get("data", pd.DataFrame())
df_registry = st.session_state.get("dimensions", pd.DataFrame())

if df_transactions.empty:
    st.warning(
        "⚠️ Your portfolio is empty! To use the rebalancing tool, you first need to add some investments."
    )
    st.page_link(
        "pages/4_📝_Transactions_&_Assets.py",
        label="Add your first transaction",
        icon="✍🏻",
    )
    st.stop()

df_pf = aggregate_by_ticker(df_transactions, in_pf_only=True)
if df_pf.empty:
    st.warning("Your portfolio has no open positions to rebalance.")
    st.stop()

ticker_list = df_pf["ticker_yf"].to_list()
df_last_closing = get_last_closing_price(ticker_list=ticker_list)

df_j = df_pf.merge(df_last_closing[["ticker_yf", "price"]], on="ticker_yf", how="left")
df_j["price"] = pd.to_numeric(df_j["price"], errors="coerce")
missing_prices = df_j.loc[
    ~np.isfinite(df_j["price"]) | df_j["price"].le(0), "ticker_yf"
]
if not missing_prices.empty:
    st.warning(f"Rebalancing requires a quote for {', '.join(missing_prices)}.")
    st.stop()

negative_holdings = df_j.loc[df_j["shares"].lt(0), "ticker_yf"]
if not negative_holdings.empty:
    st.warning(f"Check the negative share balances for {', '.join(negative_holdings)}.")
    st.stop()

df_j["current_value"] = df_j["shares"] * df_j["price"]
total_pf_value = df_j["current_value"].sum()

df_merged = df_j.merge(df_registry, on="ticker_yf", how="left").rename(
    columns={"ticker_yf": "ticker"}
)

st.markdown("## Portfolio Rebalancing")
st.markdown("Set your target weights and simulate trades to rebalance your portfolio.")

level_ui = st.radio(
    label="Rebalance at which level?",
    options=["Macro Asset Classes", "Asset Classes", "Tickers"],
    horizontal=True,
    index=2,
)

level_col = DICT_GROUPBY_LEVELS[level_ui]

if level_ui == "Tickers":
    df_grouped = df_merged[
        [level_col, "asset_class", "price", "current_value"]
    ].sort_values(level_col, ignore_index=True)
    df_grouped["asset_class"] = df_grouped["asset_class"].fillna("Unclassified")
else:
    missing_groups = df_merged.loc[df_merged[level_col].isna(), "ticker"]
    if not missing_groups.empty:
        st.warning(
            f"Set a classification for {', '.join(missing_groups)} to use this level."
        )
        st.stop()
    df_grouped = df_merged.groupby(level_col, as_index=False)["current_value"].sum()

df_grouped["current_weight"] = (df_grouped["current_value"] / total_pf_value) * 100

st.markdown("## Target Weights")
st.markdown(
    "Check and adjust the `Target Weight (%)` column. When you're done, you can save your target portfolio weights below."
)

user_id = st.session_state["user"]
is_mock = st.session_state.get("is_mock", False)
saved_targets = None if is_mock else get_user_target_weights(user_id, level_ui)

if level_ui == "Tickers":
    df_editor = df_grouped[[level_col, "asset_class", "current_weight"]].copy()
else:
    df_editor = df_grouped[[level_col, "current_weight"]].copy()

if saved_targets:
    df_editor["target_weight"] = df_editor[level_col].map(saved_targets).fillna(0.0)
else:
    df_editor["target_weight"] = round_target_weights(df_editor["current_weight"])

edited_df = st.data_editor(
    df_editor,
    column_config={
        level_col: st.column_config.TextColumn(level_ui, disabled=True),
        "asset_class": st.column_config.TextColumn("Asset Class", disabled=True),
        "current_weight": st.column_config.NumberColumn(
            "Current Weight (%)", format="%.1f %%", disabled=True
        ),
        "target_weight": st.column_config.NumberColumn(
            "Target Weight (%)", format="%.1f %%", min_value=0.0, max_value=100.0
        ),
    },
    hide_index=True,
    use_container_width=True,
)

targets_dict = dict(zip(edited_df[level_col], edited_df["target_weight"]))
try:
    validated_targets = TargetWeightModel(
        user_id=user_id, level=level_ui, targets=targets_dict
    ).targets
except ValidationError as error:
    reason = error.errors()[0].get("ctx", {}).get("error")
    st.error(str(reason) if reason else "Enter a valid weight for every target.")
    st.stop()

st.success(f"Weights sum to {sum(validated_targets.values()):.1f}%.")
if is_mock:
    st.caption("Demo targets apply to this simulation only.")
elif st.button("💾 Save these targets as default for " + level_ui):
    save_user_target_weights(user_id, level_ui, validated_targets)
    st.toast("Target weights saved to database!", icon="✅")

st.markdown("---")
st.markdown("## Rebalancing")

df_res = df_grouped.copy()
df_res["target_weight"] = df_res[level_col].map(validated_targets) / sum(
    validated_targets.values()
)

broker_fee = st.sidebar.number_input(
    "Broker fee per trade (€)",
    min_value=0.0,
    value=0.0,
    step=0.5,
    help="Used to estimate total transaction costs",
)

tab1, tab2 = st.tabs(["🔄 Standard Rebalance", "💰 Inject New Cash"])

with tab1:
    st.info(
        "Realign your portfolio to its targets. Uncheck or edit any proposed trade."
    )

    df_standard = df_res.copy()
    df_standard["target_value"] = total_pf_value * df_standard["target_weight"]
    df_standard["delta_value"] = (
        df_standard["target_value"] - df_standard["current_value"]
    )
    df_standard["delta_value"] = (
        df_standard["delta_value"]
        .where(df_standard["delta_value"].abs().ge(MIN_TRADE_VALUE), 0.0)
        .clip(lower=-df_standard["current_value"])
    )

    standard_trades = edit_standard_rebalance_trades(df_standard, level_col, level_ui)

    display_rebalance_simulation(
        positions=df_res,
        trades=standard_trades,
        level_col=level_col,
        level_ui=level_ui,
        broker_fee=broker_fee,
    )


with tab2:
    st.info(
        "Choose which holdings can trade. New cash goes toward underweight targets, "
        "with fees included in the budget."
    )

    cash_to_invest = st.number_input(
        "New Cash to Invest (€)", min_value=1.0, value=1000.0, step=100.0
    )

    ticker_options = sorted(df_merged["ticker"].unique())
    buy_tickers = st.multiselect("ETFs to buy", ticker_options, default=ticker_options)
    spend_full_budget = st.checkbox(
        "Invest all available cash, even above target weights",
        value=False,
        help=(
            "Allow buys above target to invest more cash. The whole-share plan "
            f"allows up to {WHOLE_SHARE_DRIFT_TOLERANCE_PP:g} percentage points "
            "of extra total weight deviation compared with the plan without this option."
        ),
    )
    no_sales = st.checkbox("Don't sell anything", value=True)
    sell_tickers = st.multiselect(
        "ETFs to sell", ticker_options, default=ticker_options, disabled=no_sales
    )
    if level_ui != "Tickers":
        st.caption(
            "The fractional plan splits class trades by the current sizes of the selected holdings."
        )

    cash_plan_inputs = dict(
        positions=df_merged,
        level_col=level_col,
        target_weights=df_res.set_index(level_col)["target_weight"],
        cash=cash_to_invest,
        fee=broker_fee,
        buy_tickers=buy_tickers,
        sell_tickers=[] if no_sales else sell_tickers,
        spend_full_budget=spend_full_budget,
    )
    cash_orders = plan_cash_trades(**cash_plan_inputs)
    whole_shares = plan_whole_share_trades(**cash_plan_inputs)
    if whole_shares is None:
        st.warning(
            "The whole-share optimizer could not finish. The fractional plan is available below."
        )

    traded = cash_orders.ne(0)
    displayed = traded if whole_shares is None else traded | whole_shares.ne(0)
    if displayed.any():
        orders = df_merged.loc[displayed, ["ticker", "price"]].copy()
        amounts = cash_orders.loc[displayed]
        orders["action"] = np.select(
            [amounts.gt(0), amounts.lt(0)], ["Buy", "Sell"], default="—"
        )
        orders["amount"] = amounts.abs()
        orders["units"] = orders["amount"] / orders["price"]
        orders["whole_units"] = (
            pd.NA if whole_shares is None else whole_shares.loc[displayed]
        )
        st.dataframe(
            orders,
            column_order=["ticker", "action", "amount", "units", "whole_units"],
            column_config={
                "ticker": "Ticker",
                "action": "Fractional Action",
                "amount": st.column_config.NumberColumn(
                    "Trade Amount", format="%.2f €"
                ),
                "units": st.column_config.NumberColumn(
                    "Shares (Approx.)", format="%.2f"
                ),
                "whole_units": st.column_config.NumberColumn(
                    "Whole Shares",
                    format="%d",
                    help="Positive quantities are buys. Negative quantities are sells.",
                ),
            },
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.caption("No trades match the selected ETFs, targets and budget.")

    if whole_shares is not None:
        whole_fees = whole_shares.ne(0).sum() * broker_fee
        whole_spent = whole_shares.dot(df_merged["price"]) + whole_fees
        st.caption(
            f"Whole-share plan · Cash left € {max(0.0, cash_to_invest - whole_spent):,.2f}"
            f" · Fees € {whole_fees:,.2f}. Uses the latest available closing prices."
        )
    st.markdown("#### Fractional plan")
    orders_by_group = cash_orders.groupby(df_merged[level_col]).sum()
    display_rebalance_simulation(
        positions=df_res,
        trades=df_res[level_col].map(orders_by_group),
        level_col=level_col,
        level_ui=level_ui,
        broker_fee=broker_fee,
        new_cash=cash_to_invest,
        order_count=traded.sum(),
    )

write_disclaimer()
