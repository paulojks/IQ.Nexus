import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from market import analyze, bollinger, ema, macd, rsi


def candles(values):
    return [{"time": i, "open": v, "high": v, "low": v, "close": v, "volume": 0} for i, v in enumerate(values)]


class IndicatorsTest(unittest.TestCase):
    def test_rising_series(self):
        values = [100 + i * 0.2 for i in range(80)]
        self.assertGreater(rsi(values), 90)
        self.assertGreater(macd(values)[2], 0)
        # forex: reversão à média — alta esticada vira sinal de VENDA
        result = analyze("EURUSD", "5m", candles(values))
        self.assertIn(result.direction, ("COMPRA", "NEUTRO"))
        result = analyze("BTCUSD", "5m", candles(values))
        self.assertIn(result.direction, ("VENDA", "NEUTRO"))
        # cripto: segue tendência
        result = analyze("BTCUSD", "5m", candles(values))
        self.assertIn(result.direction, ("COMPRA", "NEUTRO"))

    def test_falling_series(self):
        values = [120 - i * 0.2 for i in range(80)]
        self.assertLess(rsi(values), 10)
        result = analyze("EURUSD", "5m", candles(values))
        self.assertIn(result.direction, ("COMPRA", "NEUTRO"))
        result = analyze("BTCUSD", "5m", candles(values))
        self.assertIn(result.direction, ("VENDA", "NEUTRO"))

    def test_helpers(self):
        self.assertEqual(len(ema([1, 2, 3], 2)), 3)
        upper, middle, lower = bollinger([10] * 20)
        self.assertEqual((upper, middle, lower), (10, 10, 10))


if __name__ == "__main__":
    unittest.main()
