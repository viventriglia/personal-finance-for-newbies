import streamlit as st
import pandas as pd
import numpy as np

from database.auth import login_user, register_user
from database.fetch import load_data


def show_historical_price_fallbacks(fallbacks: dict[str, str]) -> None:
    for ticker, source in fallbacks.items():
        st.warning(
            f"Missing historical closes for **{ticker}** were supplemented with "
            f"**{source}** on Yahoo Finance, a listing of the same share class."
        )


def write_disclaimer() -> None:
    st.markdown("***")
    st.markdown(
        '<center> <span style="font-size:0.7em; font-style:italic">\
        This content is for educational purposes only and is under no circumstances intended\
        to be used or considered as financial or investment advice\
        </span> </center>',
        unsafe_allow_html=True,
    )


def write_load_message(df_data: pd.DataFrame, df_dimensions: pd.DataFrame) -> None:
    n_transactions = df_data.shape[0]
    n_tickers = df_data["ticker"].nunique()
    min_date, max_date = (
        str(df_data["transaction_date"].min())[:10],
        str(df_data["transaction_date"].max())[:10],
    )
    set_data_tickers = sorted(df_data["ticker"].unique())
    set_dimensions_tickers = sorted(df_dimensions["ticker"].unique())
    n_data_na = df_data.isnull().sum().sum()
    n_dimensions_na = df_dimensions.isnull().sum().sum()

    if n_data_na > 0 or n_dimensions_na > 0:
        st.error(
            f"There are null values: {n_data_na} among transactions, {n_dimensions_na} among tickers' descriptions"
        )
        st.stop()

    if set_data_tickers != set_dimensions_tickers:
        st.warning(
            "There is some inconsistency between the tickers traded and the tickers' descriptions"
        )

    st.success(
        f"Successfully loaded **{n_transactions} transactions** relating to **{n_tickers} tickers** and spanning from {min_date} to {max_date}"
    )


def login_or_register() -> None:
    st.markdown("## Who wants to access PFN?")
    st.sidebar.write("Login or register:")
    login_sidebar = st.sidebar.selectbox(
        " ", ["Login", "Register"], label_visibility="collapsed"
    )

    if login_sidebar == "Register":
        with st.form("register_form"):
            username = st.text_input("Username")
            password = st.text_input("Password", type="password")
            submit = st.form_submit_button("Register")
        if submit:
            if register_user(username, password):
                st.success("Registration successful: you can now log in!", icon="✅")
            else:
                st.error("Sorry, username already taken")

    elif login_sidebar == "Login":
        with st.form("login_form"):
            username = st.text_input("Username")
            password = st.text_input("Password", type="password")
            submit = st.form_submit_button("Login")
        if submit:
            if login_user(username, password):
                st.session_state["user"] = username
                st.rerun()
            else:
                st.error("Sorry, invalid credentials")
    st.stop()


def check_session_sidebar():
    if "user" in st.session_state:
        st.sidebar.write(
            f"Logged in as: **{st.session_state['user']}**", unsafe_allow_html=True
        )
        if st.sidebar.button("Logout", use_container_width=True):
            for key in list(st.session_state.keys()):
                del st.session_state[key]
            st.rerun()
    else:
        login_or_register()
        st.stop()


def ensure_data_is_loaded():
    if "data" not in st.session_state:
        user = st.session_state.get("user")
        if user:
            df_t, df_a = load_data(user, is_mock=False)
            st.session_state["data"] = df_t
            st.session_state["dimensions"] = df_a
            st.session_state["is_mock"] = False


def edit_standard_rebalance_trades(
    orders: pd.DataFrame,
    level_col: str,
    level_ui: str,
) -> pd.Series:
    columns = [level_col, "current_value", "target_value", "delta_value"]
    if level_ui == "Tickers":
        columns.insert(1, "asset_class")
    editable = orders[columns].copy()
    editable.insert(0, "execute", True)

    edited = st.data_editor(
        editable,
        column_config={
            "execute": st.column_config.CheckboxColumn("Execute?"),
            level_col: st.column_config.TextColumn(level_ui, disabled=True),
            "asset_class": st.column_config.TextColumn("Asset Class", disabled=True),
            "current_value": st.column_config.NumberColumn(
                "Current Value", format="%.2f €", disabled=True
            ),
            "target_value": st.column_config.NumberColumn(
                "Target Value", format="%.2f €", disabled=True
            ),
            "delta_value": st.column_config.NumberColumn(
                "Trade Amount (+ Buy, − Sell)", format="%.2f €"
            ),
        },
        hide_index=True,
        use_container_width=True,
        key=f"standard_rebalance_{level_col}",
    )
    return edited["delta_value"].where(edited["execute"].eq(True), 0.0)


def display_rebalance_simulation(
    positions: pd.DataFrame,
    trades: pd.Series,
    level_col: str,
    level_ui: str,
    broker_fee: float,
    new_cash: float | None = None,
    order_count: int | None = None,
):
    if (
        not np.isfinite(trades).all()
        or trades.lt(-positions["current_value"] - 1e-8).any()
    ):
        st.warning("Enter valid trade amounts and keep sales within your holdings.")
        return

    fees = (trades.ne(0).sum() if order_count is None else order_count) * broker_fee
    cash_needed = trades.sum() + fees
    col1, col2, *extra = st.columns(2 if new_cash is None else 3)
    col1.metric(
        "Net Cash Required",
        f"€ {cash_needed:,.2f}",
        help="Buys minus sale proceeds, including estimated fees.",
    )
    col2.metric("Estimated Fees", f"€ {fees:,.2f}")
    if extra:
        extra[0].metric("Cash Left Over", f"€ {max(0.0, new_cash - cash_needed):,.2f}")

    st.markdown("### Simulation after rebalancing")
    df_sim = positions.copy()
    df_sim["sim_final_value"] = df_sim["current_value"] + trades
    sim_total_value = df_sim["sim_final_value"].sum()
    df_sim["sim_weight"] = (
        df_sim["sim_final_value"].div(sim_total_value or np.nan) * 100
    )
    df_sim["target_weight_perc"] = df_sim["target_weight"] * 100
    df_sim["deviation"] = df_sim["sim_weight"] - df_sim["target_weight_perc"]

    cols_to_display = [level_col, "target_weight_perc", "sim_weight", "deviation"]
    rename_cols = {
        level_col: level_ui,
        "target_weight_perc": "Target Weight (%)",
        "sim_weight": "Simulated Weight (%)",
        "deviation": "Deviation (%)",
    }

    if level_ui == "Tickers":
        cols_to_display.insert(1, "asset_class")
        rename_cols["asset_class"] = "Asset Class"

    if new_cash is None and level_ui == "Tickers":
        df_sim["Shares to Trade (Approx.)"] = trades / df_sim["price"]
        cols_to_display.append("Shares to Trade (Approx.)")

    st.dataframe(
        df_sim[cols_to_display]
        .rename(columns=rename_cols)
        .style.format(
            {
                "Target Weight (%)": "{:.1f}%",
                "Simulated Weight (%)": "{:.1f}%",
                "Deviation (%)": "{:+.1f}%",
                "Shares to Trade (Approx.)": "{:+.2f}",
            },
            na_rep="—",
        )
        .map(
            lambda x: "color: #ff4b4b" if abs(x) > 1 else "color: #09ab3b",
            subset=["Deviation (%)"],
        ),
        hide_index=True,
        use_container_width=True,
    )
