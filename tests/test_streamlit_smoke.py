import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))


class StreamlitSmokeTest(unittest.TestCase):
    def test_home_renders_login_without_credentials(self):
        page = next(SRC.glob("*Home.py"))
        with patch("database.auth.init_connection") as connect:
            app = AppTest.from_file(str(page)).run()

        self.assertFalse(app.exception, app.exception)
        self.assertIn("Username", [widget.label for widget in app.text_input])
        connect.assert_not_called()

    def test_rebalancing_renders_both_plans_and_respects_the_budget(self):
        page = next((SRC / "pages").glob("*Rebalancing.py"))
        app = AppTest.from_file(str(page))
        tickers = ["AAA.MI", "BBB.MI"]
        app.session_state["user"] = "test-user"
        app.session_state["data"] = pd.DataFrame(
            {
                "ticker_yf": tickers,
                "shares": [400, 600],
                "ap_amount": [2400, 2400],
                "fees": 0.0,
            }
        )
        app.session_state["dimensions"] = pd.DataFrame(
            {
                "ticker_yf": tickers,
                "asset_class": ["Stock", "Bond"],
                "macro_asset_class": ["Equity", "Fixed Income"],
            }
        )
        quotes = pd.DataFrame({"ticker_yf": tickers, "price": [6.0, 4.0]})
        with patch("utils.market.get_last_closing_price", return_value=quotes), patch(
            "database.fetch.get_user_target_weights",
            return_value=dict.fromkeys(tickers, 50),
        ):
            app.run()
            self.assertFalse(app.exception, app.exception)
            self.assertTrue(
                next(w for w in app.checkbox if w.label == "Don't sell anything").value
            )
            next(
                w for w in app.number_input if w.label.startswith("New Cash")
            ).set_value(12)
            next(
                w for w in app.number_input if w.label.startswith("Broker fee")
            ).set_value(1)
            next(w for w in app.checkbox if w.label.startswith("Invest all")).check()
            app.run()

        self.assertFalse(app.exception, app.exception)
        orders = next(
            frame.value for frame in app.dataframe if "whole_units" in frame.value
        )
        self.assertIn("units", orders.columns)
        self.assertEqual(
            orders.set_index("ticker")["whole_units"].to_dict(),
            dict.fromkeys(tickers, 1),
        )
        self.assertTrue(
            any("Cash left € 0.00 · Fees € 2.00" in item.value for item in app.caption)
        )
