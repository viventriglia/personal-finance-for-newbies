import sys
import unittest
from math import sqrt
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core.aggregation import get_wealth_history
from core.rebalancing import plan_cash_trades, plan_whole_share_trades, round_target_weights
from core.returns import (
    get_period_returns,
    get_portfolio_return_series,
    get_rolling_returns,
)
from core.risk import get_portfolio_relative_risk_contribution, sharpe_ratio, sortino_ratio
from database.fetch import save_user_target_weights
from utils.listings import get_alternate_listings
from utils.market import _get_ticker_history, get_full_price_history
from utils.plot import plot_wealth


class WealthHistoryTest(unittest.TestCase):
    def test_wealth_chart_leaves_missing_valuations_as_gaps(self):
        days = pd.date_range("2025-01-03", periods=6)
        history = pd.DataFrame(
            {
                "ap_daily_value": [100.0, 110.0, float("nan"), float("nan"), 0.0, 120.0],
                "ap_partial_daily_value": [None, None, 42.0, 45.0, None, None],
                "ap_cum_spent": [100.0, 100.0, 100.0, 100.0, 0.0, 100.0],
            },
            index=days,
        )
        history["diff_previous_day"] = history["ap_daily_value"].diff()
        history["ap_cum_pnl"] = history["ap_daily_value"] - history["ap_cum_spent"]
        figure = plot_wealth(history)
        first_segment, second_segment, partial, capital = figure.data
        self.assertEqual(list(first_segment.x), list(days[:2]))
        self.assertEqual(list(second_segment.x), list(days[-2:]))
        self.assertEqual(second_segment.y[0], 0)
        for segment in (first_segment, second_segment):
            self.assertEqual(segment.fill, "tozeroy")
            self.assertIsNone(segment.stackgroup)
            self.assertFalse(segment.connectgaps)
        self.assertEqual(figure.layout.xaxis.hoverformat, "%d/%m/%Y")
        self.assertEqual(partial.name, "Priced positions only")
        self.assertEqual(partial.y[2], 42)
        self.assertTrue(pd.isna(partial.y[0]))
        self.assertEqual(capital.y[2], 100)
        self.assertEqual(capital.customdata[2], "—")

    def test_history_requests_only_open_positions_and_keeps_partial_sales(self):
        days = pd.to_datetime(["2025-01-03", "2025-01-04", "2025-01-06", "2025-01-07"])
        transactions = pd.DataFrame(
            {
                "ticker_yf": ["LCWD.MI", "BBB.MI", "LCWD.MI", "BBB.MI"],
                "transaction_date": [days[0], days[0], days[2], days[3]],
                "shares": [1, 2, -1, -1],
                "ap_amount": [100.0, 200.0, -150.0, -110.0],
            }
        )
        prices = {
            "BBB.MI": pd.Series([100.0, 110.0, 110.0], index=days[[0, 2, 3]]),
        }
        with patch("core.aggregation.get_full_price_history", return_value=prices) as load:
            wealth = get_wealth_history(transactions)
        load.assert_called_once_with(["BBB.MI"], {"BBB.MI": days[0]})
        self.assertEqual(wealth.loc[days, "ap_daily_value"].tolist(), [200, 200, 220, 110])
        self.assertEqual(wealth.loc[days, "ap_cum_spent"].tolist(), [200, 200, 200, 90])
        self.assertEqual(wealth.loc[days[-1], "ap_cum_pnl"], 20)
        self.assertFalse(wealth.loc[days[1], "is_pricing_day"])
        returns = get_portfolio_return_series(wealth).loc[days[0]:days[-1]]
        self.assertAlmostEqual(returns.loc[days[2]], 0.10)
        self.assertAlmostEqual(returns.loc[days[3]], 0.0)

    def test_closed_portfolio_does_not_request_prices(self):
        transactions = pd.DataFrame(
            {
                "ticker_yf": ["LCWD.MI", "LCWD.MI"],
                "transaction_date": pd.to_datetime(["2025-01-03", "2025-01-06"]),
                "shares": [1, -1],
                "ap_amount": [100.0, -150.0],
            }
        )
        with patch("core.aggregation.get_full_price_history") as load:
            wealth = get_wealth_history(transactions)
        load.assert_not_called()
        self.assertTrue(wealth.empty)

    def test_partial_valuation_uses_only_priced_holdings(self):
        days = pd.bdate_range("2025-01-06", periods=4)
        transactions = pd.DataFrame(
            {
                "ticker_yf": ["AAA.MI", "BBB.MI"],
                "transaction_date": [days[0], days[0]],
                "shares": [2, 1],
                "ap_amount": [200.0, 50.0],
            }
        )
        prices = {
            "AAA.MI": pd.Series([100.0, 102.0, 104.0], index=days[1:]),
            "BBB.MI": pd.Series([50.0, 51.0], index=days[2:]),
        }
        with patch("core.aggregation.get_full_price_history", return_value=prices):
            wealth = get_wealth_history(transactions)
        self.assertTrue(pd.isna(wealth.loc[days[0], "ap_partial_daily_value"]))
        self.assertEqual(wealth.loc[days[1], "ap_partial_daily_value"], 200)
        self.assertTrue(pd.isna(wealth.loc[days[1], "ap_daily_value"]))
        self.assertEqual(wealth.loc[days[2], "ap_daily_value"], 254)
        self.assertTrue(pd.isna(wealth.loc[days[2], "ap_partial_daily_value"]))
        self.assertEqual(get_portfolio_return_series(wealth).index[0], days[3])

    def test_weekend_purchase_uses_the_most_recent_quote(self):
        friday, saturday, monday = pd.to_datetime(
            ["2025-01-03", "2025-01-04", "2025-01-06"]
        )
        transactions = pd.DataFrame(
            {
                "ticker_yf": ["AAA.MI"],
                "transaction_date": [saturday],
                "shares": [1],
                "ap_amount": [100.0],
            }
        )
        prices = {"AAA.MI": pd.Series([100.0, 110.0], index=[friday, monday])}
        with patch("core.aggregation.get_full_price_history", return_value=prices):
            wealth = get_wealth_history(transactions)
        self.assertEqual(wealth.loc[saturday, "ap_daily_value"], 100)
        monthly = get_portfolio_return_series(wealth, period="ME", last_day=monday)
        self.assertAlmostEqual(monthly.iloc[0], 0.10)


class MarketHistoryTest(unittest.TestCase):
    def test_fallback_extends_history_with_same_currency_quotes(self):
        days = pd.to_datetime(["2024-11-04", "2026-11-05", "2026-11-06"])
        primary = Mock(ticker="FUND.MI", history_metadata={"currency": "EUR"})
        primary.history.return_value = pd.DataFrame({"Close": [60.0]}, index=days[1:2])
        paris = Mock(ticker="OTHER.PA")
        paris.history.return_value = pd.DataFrame(
            {"Close": [59.0, 61.0, 62.0]}, index=days
        )
        self.addCleanup(_get_ticker_history.clear)
        for currency in ("EUR", "USD"):
            with self.subTest(currency=currency):
                _get_ticker_history.clear()
                paris.history_metadata = {"currency": currency}
                with patch("utils.market.yf.Ticker", side_effect=[primary, paris]), patch(
                    "utils.market.get_alternate_listings", return_value=["OTHER.PA"]
                ) as lookup:
                    history = get_full_price_history(
                        ["FUND.MI"], {"FUND.MI": days[0]}
                    )["FUND.MI"]
                lookup.assert_called_once_with("FUND.MI", "EUR")
                self.assertEqual(history.loc[days[1]], 60)
                self.assertNotIn(days[2], history.index)
                if currency == "EUR":
                    self.assertEqual(history.loc[days[0]], 59)
                    self.assertEqual(history.attrs["historical_fallback"], "OTHER.PA")
                else:
                    self.assertNotIn(days[0], history.index)

    def test_listing_lookup_uses_verified_share_class_instead_of_ticker_similarity(self):
        primary = [{"ticker": "FUND", "exchCode": "IM", "shareClassFIGI": "SAME_CLASS"}]
        alternatives = primary + [
            {"ticker": "FUND", "exchCode": "FP", "shareClassFIGI": "OTHER_CLASS"},
            {"ticker": "OTHER", "exchCode": "FP", "shareClassFIGI": "SAME_CLASS"},
        ]
        get_alternate_listings.clear()
        self.addCleanup(get_alternate_listings.clear)
        with patch("utils.listings._map_listing", side_effect=[primary, alternatives]):
            self.assertEqual(get_alternate_listings("FUND.MI", "EUR"), ["OTHER.PA"])


class ClassReturnsTest(unittest.TestCase):
    def setUp(self):
        self.prices = pd.DataFrame(
            {"AAA.MI": [100, 110, 132, 125], "BBB.MI": [100, 110, 110, 117]},
            index=pd.bdate_range("2025-01-06", periods=4),
        )
        self.shares = pd.Series({"BBB.MI": 1, "AAA.MI": 3})
        self.registry = pd.DataFrame(
            {"ticker_yf": ["AAA.MI", "BBB.MI"], "asset_class": ["Stocks", "Stocks"]}
        )

    def test_daily_weekly_and_rolling_use_the_class_basket_value(self):
        daily = get_period_returns(
            self.prices, self.registry, self.shares, None, "asset_class"
        )["Stocks"]
        weekly = get_period_returns(
            self.prices, self.registry, self.shares, "W", "asset_class"
        )["Stocks"]
        rolling = get_rolling_returns(
            self.prices, self.registry, self.shares, 2, "asset_class"
        )["Stocks"]
        self.assertAlmostEqual(daily.iloc[0], 0.10)
        self.assertAlmostEqual(daily.iloc[1], 0.15)
        self.assertAlmostEqual(weekly.iloc[0], 492 / 400 - 1)
        self.assertAlmostEqual(rolling.iloc[2], 506 / 400 - 1)

    def test_class_contributions_sum_the_underlying_ticker_contributions(self):
        shares = self.shares.to_frame("n_shares")
        ticker_risk = get_portfolio_relative_risk_contribution(
            self.prices, shares, self.registry, "ticker"
        )
        class_risk = get_portfolio_relative_risk_contribution(
            self.prices, shares, self.registry, "asset_class"
        )
        self.assertAlmostEqual(ticker_risk.loc["AAA.MI", "pf_weight"], 375 / 492)
        self.assertAlmostEqual(ticker_risk["relative_risk_contribution"].sum(), 1)
        pd.testing.assert_series_equal(
            class_risk.loc["Stocks"], ticker_risk.sum(), check_names=False
        )


class RiskRatiosTest(unittest.TestCase):
    def test_sharpe_uses_period_risk_free_rate(self):
        annual_target = 0.10
        periods_per_year = 4
        period_target = 1.10 ** 0.25 - 1
        returns = period_target + pd.Series([0.06, 0.04, -0.01, -0.01, float("nan")])

        self.assertAlmostEqual(
            sharpe_ratio(returns, periods_per_year, annual_target),
            2 * 0.02 / sqrt(0.0038 / 3),
        )

    def test_sortino_uses_standard_deviation_of_negative_returns(self):
        returns = pd.Series([0.04, -0.02, -0.04, 0.06, float("nan")])
        self.assertAlmostEqual(
            sortino_ratio(returns, trading_days=4, risk_free_rate=0.10),
            -0.06 / (2 * sqrt(0.0002)),
        )
        self.assertTrue(pd.isna(sortino_ratio(pd.Series([0.01, 0.02]))))


class TargetWeightsTest(unittest.TestCase):
    def test_default_targets_sum_to_100_after_rounding(self):
        rounded = round_target_weights(pd.Series([100 / 6] * 6))
        self.assertAlmostEqual(rounded.sum(), 100.0)
        self.assertEqual(rounded.tolist(), [16.7, 16.7, 16.7, 16.7, 16.6, 16.6])

    def test_invalid_targets_are_rejected_before_touching_mongo(self):
        for targets in (
            {"AAA.MI": 40, "BBB.MI": 20},
            {"AAA.MI": 110, "BBB.MI": -10},
            {"AAA.MI": float("nan"), "BBB.MI": 100},
        ):
            with self.subTest(targets=targets), patch(
                "database.fetch.init_connection"
            ) as connect:
                with self.assertRaises(ValidationError):
                    save_user_target_weights("test-user", "Tickers", targets)
                connect.assert_not_called()

    def test_valid_targets_are_saved(self):
        targets = {"AAA.MI": 60.0, "BBB.MI": 40.0}
        with patch("database.fetch.init_connection") as connect:
            save_user_target_weights("test-user", "Tickers", targets)
        call = connect.return_value["pfn"]["target_weights"].update_one.call_args
        self.assertEqual(call.args[0], {"user_id": "test-user", "level": "Tickers"})
        self.assertEqual(call.args[1]["$set"]["targets"], targets)
        self.assertTrue(call.kwargs["upsert"])


class CashRebalancingTest(unittest.TestCase):
    def setUp(self):
        self.positions = pd.DataFrame(
            {
                "ticker": ["AAA.MI", "BBB.MI", "CCC.MI", "DDD.MI"],
                "asset_class": ["Stock", "Stock", "Bond", "Bond"],
                "current_value": [700.0, 100.0, 150.0, 50.0],
            }
        )
        self.targets = pd.Series({"Stock": 0.3, "Bond": 0.7})

    def test_whole_share_plan_uses_sales_and_reserves_fees(self):
        positions = self.positions.assign(price=10.0, shares=self.positions.current_value / 10)
        trades = plan_whole_share_trades(
            positions, "asset_class", self.targets, 100, 2, ["DDD.MI"], ["BBB.MI"]
        )
        self.assertEqual(trades.tolist(), [0, -10, 0, 19])
        self.assertEqual(trades.dot(positions["price"]) + 2 * trades.ne(0).sum(), 94)

    def test_whole_share_plan_only_exceeds_targets_within_drift_tolerance(self):
        positions = pd.DataFrame(
            {
                "ticker": ["AAA.MI", "BBB.MI"],
                "price": [6.0, 4.0],
                "shares": [4, 6],
                "current_value": [24.0, 24.0],
            }
        )
        targets = pd.Series({"AAA.MI": 0.5, "BBB.MI": 0.5})
        args = (positions, "ticker", targets, 12, 1, ["AAA.MI", "BBB.MI"], [])
        self.assertEqual(plan_whole_share_trades(*args).tolist(), [0, 0])
        self.assertEqual(
            plan_whole_share_trades(*args, spend_full_budget=True).tolist(), [0, 0]
        )

        # The same two orders change the weights less in a larger portfolio.
        positions[["shares", "current_value"]] *= 100
        self.assertEqual(plan_whole_share_trades(*args).tolist(), [0, 0])
        self.assertEqual(
            plan_whole_share_trades(*args, spend_full_budget=True).tolist(), [1, 1]
        )

    def test_full_budget_allows_buys_above_target(self):
        for ticker, expected in (("AAA.MI", [998, 0, 0, 0]), ("DDD.MI", [0, 0, 0, 998])):
            with self.subTest(ticker=ticker):
                trades = plan_cash_trades(
                    self.positions, "asset_class", self.targets, 1000, 2, [ticker], [],
                    spend_full_budget=True,
                )
                self.assertEqual(trades.tolist(), expected)

    def test_buy_only_uses_cash_after_fees_for_selected_ticker(self):
        trades = plan_cash_trades(
            self.positions, "asset_class", self.targets, 100.0, 2.0, ["DDD.MI"], []
        )
        self.assertEqual(trades.tolist(), [0, 0, 0, 98])

    def test_selected_sale_is_capped_and_net_proceeds_fund_both_buys(self):
        trades = plan_cash_trades(
            self.positions,
            "asset_class",
            self.targets,
            100.0,
            2.0,
            ["CCC.MI", "DDD.MI"],
            ["BBB.MI"],
        )
        self.assertEqual(trades.tolist(), [0, -100, 145.5, 48.5])
        self.assertAlmostEqual(trades.sum() + 3 * 2.0, 100.0)

    def test_budget_can_cover_only_one_order(self):
        trades = plan_cash_trades(
            self.positions,
            "asset_class",
            self.targets,
            6.0,
            5.0,
            ["CCC.MI", "DDD.MI"],
            [],
        )
        self.assertEqual(trades.tolist(), [0, 0, 1, 0])
