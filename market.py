"""Public market data and transparent technical indicators.

Data source: Yahoo Finance chart endpoint (public, no API key). This module
only reads market data. It never connects to a broker and never places orders.
"""
from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from statistics import mean, pstdev

YAHOO_SYMBOLS = {
    "EURUSD": "EURUSD=X",
    "GBPUSD": "GBPUSD=X",
    "USDJPY": "JPY=X",
    "AUDUSD": "AUDUSD=X",
    "USDCAD": "CAD=X",
    "USDCHF": "CHF=X",
    "NZDUSD": "NZDUSD=X",
    "EURGBP": "EURGBP=X",
    "BTCUSD": "BTC-USD",
    "ETHUSD": "ETH-USD",
    "XAUUSD": "GC=F",
}

TIMEFRAMES = {
    "1m": ("1m", "1d", 60),
    "5m": ("5m", "5d", 300),
    "15m": ("15m", "5d", 900),
    "30m": ("30m", "1mo", 1800),
    "1h": ("60m", "3mo", 3600),
    "4h": ("60m", "6mo", 14400),  # aggregated from 1h candles below
    "1d": ("1d", "1y", 86400),
}

_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
CACHE_SECONDS = 45


@dataclass
class Analysis:
    asset: str
    timeframe: str
    price: float
    candle_time: int
    rsi: float
    macd: float
    macd_signal: float
    macd_histogram: float
    bollinger_upper: float
    bollinger_middle: float
    bollinger_lower: float
    ema_fast: float
    ema_slow: float
    score: int
    direction: str
    confidence: str
    reasons: list[str]
    candles: list[dict]

    def public(self) -> dict:
        data = self.__dict__.copy()
        data["candles"] = self.candles[-80:]
        return data


def ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2 / (period + 1)
    out = [values[0]]
    for value in values[1:]:
        out.append(value * k + out[-1] * (1 - k))
    return out


def rsi(values: list[float], period: int = 14) -> float:
    if len(values) <= period:
        return 50.0
    gains, losses = [], []
    for prev, cur in zip(values[:-1], values[1:]):
        delta = cur - prev
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = mean(gains[:period])
    avg_loss = mean(losses[:period])
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    return 100 - (100 / (1 + avg_gain / avg_loss))


def macd(values: list[float]) -> tuple[float, float, float]:
    fast, slow = ema(values, 12), ema(values, 26)
    line = [a - b for a, b in zip(fast, slow)]
    signal = ema(line, 9)
    return line[-1], signal[-1], line[-1] - signal[-1]


def bollinger(values: list[float], period: int = 20, deviations: float = 2) -> tuple[float, float, float]:
    window = values[-period:]
    middle = mean(window)
    spread = pstdev(window) * deviations
    return middle + spread, middle, middle - spread


def aggregate(candles: list[dict], factor: int) -> list[dict]:
    out = []
    for i in range(0, len(candles) - factor + 1, factor):
        chunk = candles[i:i + factor]
        out.append({
            "time": chunk[0]["time"], "open": chunk[0]["open"],
            "high": max(c["high"] for c in chunk), "low": min(c["low"] for c in chunk),
            "close": chunk[-1]["close"], "volume": sum(c.get("volume") or 0 for c in chunk),
        })
    return out


def fetch_candles(asset: str, timeframe: str, *, force: bool = False) -> list[dict]:
    asset = asset.upper().replace("/", "")
    if asset not in YAHOO_SYMBOLS:
        raise ValueError(f"Ativo não suportado: {asset}")
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"Timeframe não suportado: {timeframe}")
    key = (asset, timeframe)
    cached = _cache.get(key)
    if cached and not force and time.time() - cached[0] < CACHE_SECONDS:
        return cached[1]

    interval, range_, _seconds = TIMEFRAMES[timeframe]
    symbol = urllib.parse.quote(YAHOO_SYMBOLS[asset], safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval={interval}&range={range_}&includePrePost=false"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 IQ-NEXUS-Market/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.load(response)
    result = payload["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    candles = []
    for ts, o, h, l, c, v in zip(result["timestamp"], quote["open"], quote["high"], quote["low"], quote["close"], quote.get("volume") or []):
        if None in (o, h, l, c):
            continue
        candles.append({"time": int(ts), "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": float(v or 0)})
    if timeframe == "4h":
        candles = aggregate(candles, 4)
    if len(candles) < 35:
        raise RuntimeError(f"Dados insuficientes para {asset} {timeframe}: {len(candles)} candles")
    _cache[key] = (time.time(), candles)
    return candles


def analyze(asset: str, timeframe: str = "5m", candles: list[dict] | None = None) -> Analysis:
    candles = candles or fetch_candles(asset, timeframe)
    closes = [c["close"] for c in candles]
    price = closes[-1]
    rsi_value = rsi(closes)
    macd_value, signal_value, hist = macd(closes)
    upper, middle, lower = bollinger(closes)
    ema_fast, ema_slow = ema(closes, 9)[-1], ema(closes, 21)[-1]

    score, reasons = 0, []
    if ema_fast > ema_slow:
        score += 2; reasons.append("EMA 9 acima da EMA 21 (tendência curta de alta)")
    elif ema_fast < ema_slow:
        score -= 2; reasons.append("EMA 9 abaixo da EMA 21 (tendência curta de baixa)")
    if hist > 0:
        score += 2; reasons.append("MACD acima da linha de sinal")
    elif hist < 0:
        score -= 2; reasons.append("MACD abaixo da linha de sinal")
    if 55 <= rsi_value < 70:
        score += 1; reasons.append(f"RSI em {rsi_value:.1f}, força compradora sem sobrecompra")
    elif 30 < rsi_value <= 45:
        score -= 1; reasons.append(f"RSI em {rsi_value:.1f}, força vendedora sem sobrevenda")
    elif rsi_value >= 70:
        score -= 1; reasons.append(f"RSI em {rsi_value:.1f}, sobrecompra: cautela para compra")
    elif rsi_value <= 30:
        score += 1; reasons.append(f"RSI em {rsi_value:.1f}, sobrevenda: cautela para venda")
    if price > middle:
        score += 1; reasons.append("Preço acima da média central de Bollinger")
    elif price < middle:
        score -= 1; reasons.append("Preço abaixo da média central de Bollinger")
    if price >= upper:
        score -= 1; reasons.append("Preço na banda superior de Bollinger (esticado)")
    elif price <= lower:
        score += 1; reasons.append("Preço na banda inferior de Bollinger (esticado)")

    direction = "CALL" if score >= 3 else "PUT" if score <= -3 else "NEUTRO"
    confidence = "alta" if abs(score) >= 5 else "média" if abs(score) >= 3 else "baixa"
    return Analysis(
        asset=asset.upper(), timeframe=timeframe, price=price, candle_time=candles[-1]["time"],
        rsi=rsi_value, macd=macd_value, macd_signal=signal_value, macd_histogram=hist,
        bollinger_upper=upper, bollinger_middle=middle, bollinger_lower=lower,
        ema_fast=ema_fast, ema_slow=ema_slow, score=score, direction=direction,
        confidence=confidence, reasons=reasons, candles=candles,
    )


def supported_assets() -> list[str]:
    return sorted(YAHOO_SYMBOLS)
