"""Public market data and transparent technical indicators.

Data source: Yahoo Finance chart endpoint (public, no API key). This module
only reads market data. It never connects to a broker and never places orders.
"""
from __future__ import annotations

import json
import os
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
    "EURJPY": "EURJPY=X", "GBPJPY": "GBPJPY=X", "AUDJPY": "AUDJPY=X",
    "EURAUD": "EURAUD=X", "GBPAUD": "GBPAUD=X", "EURCHF": "EURCHF=X",
    "USDMXN": "MXN=X", "USDBRL": "BRL=X",
    "XAGUSD": "SI=F",
    "SOLUSD": "SOL-USD", "XRPUSD": "XRP-USD", "DOGEUSD": "DOGE-USD",
    "ADAUSD": "ADA-USD", "LTCUSD": "LTC-USD",
    "US500": "^GSPC", "NAS100": "^NDX", "US30": "^DJI",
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
_sources: dict[tuple[str, str], str] = {}
CACHE_SECONDS = 45
# Forex/ouro via Twelve Data: cache maior para economizar a cota gratuita
# (800 créditos/dia). Com 240s, 3 pares consomem ~45 créditos/hora em vez de 180.
TWELVEDATA_CACHE_SECONDS = 240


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
    source: str = "Yahoo Finance"
    adx: float = 0.0
    trend: str = "lateral"
    confluence: str = ""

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


def adx(candles: list[dict], period: int = 14) -> float:
    """ADX clássico (Wilder): força da tendência, 0-100. Abaixo de ~18, lateral."""
    if len(candles) < period * 2 + 1:
        return 0.0
    trs, plus_dm, minus_dm = [], [], []
    for prev, cur in zip(candles[:-1], candles[1:]):
        trs.append(max(cur["high"] - cur["low"],
                       abs(cur["high"] - prev["close"]),
                       abs(cur["low"] - prev["close"])))
        up = cur["high"] - prev["high"]
        down = prev["low"] - cur["low"]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)

    def wilder(values: list[float]) -> list[float]:
        out = [sum(values[:period])]
        for v in values[period:]:
            out.append(out[-1] - out[-1] / period + v)
        return out

    tr_s, plus_s, minus_s = wilder(trs), wilder(plus_dm), wilder(minus_dm)
    dx = []
    for tr, plus, minus in zip(tr_s, plus_s, minus_s):
        if tr == 0:
            dx.append(0.0)
            continue
        plus_di, minus_di = 100 * plus / tr, 100 * minus / tr
        total = plus_di + minus_di
        dx.append(100 * abs(plus_di - minus_di) / total if total else 0.0)
    if len(dx) < period:
        return dx[-1] if dx else 0.0
    value = mean(dx[:period])
    for v in dx[period:]:
        value = (value * (period - 1) + v) / period
    return value


# Quantos candles do timeframe atual formam o timeframe maior de referência
HIGHER_FACTOR = {"1m": 5, "5m": 12, "15m": 4, "30m": 4, "1h": 4, "4h": 6, "1d": 5}
HIGHER_LABEL = {"1m": "5m", "5m": "1h", "15m": "1h", "30m": "2h", "1h": "4h", "4h": "1d", "1d": "1sem"}


def higher_trend(candles: list[dict], timeframe: str) -> str:
    """Tendência do timeframe maior, agregando os próprios candles."""
    factor = HIGHER_FACTOR.get(timeframe, 4)
    higher = aggregate(candles, factor)
    if len(higher) < 25:
        return "indefinida"
    closes = [c["close"] for c in higher]
    fast, slow = ema(closes, 9)[-1], ema(closes, 21)[-1]
    if fast > slow and closes[-1] > slow:
        return "alta"
    if fast < slow and closes[-1] < slow:
        return "baixa"
    return "lateral"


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


COINBASE_PRODUCTS = {"BTCUSD": "BTC-USD", "ETHUSD": "ETH-USD", "SOLUSD": "SOL-USD",
                     "XRPUSD": "XRP-USD", "DOGEUSD": "DOGE-USD", "ADAUSD": "ADA-USD",
                     "LTCUSD": "LTC-USD"}
COINBASE_GRANULARITY = {"1m": (60, 1), "5m": (300, 1), "15m": (900, 1), "30m": (900, 2),
                        "1h": (3600, 1), "4h": (3600, 4), "1d": (86400, 1)}
TWELVEDATA_SYMBOLS = {"EURUSD": "EUR/USD", "GBPUSD": "GBP/USD", "USDJPY": "USD/JPY",
                      "AUDUSD": "AUD/USD", "USDCAD": "USD/CAD", "USDCHF": "USD/CHF",
                      "NZDUSD": "NZD/USD", "EURGBP": "EUR/GBP", "XAUUSD": "XAU/USD",
                      "BTCUSD": "BTC/USD", "ETHUSD": "ETH/USD",
                      "EURJPY": "EUR/JPY", "GBPJPY": "GBP/JPY", "AUDJPY": "AUD/JPY",
                      "EURAUD": "EUR/AUD", "GBPAUD": "GBP/AUD", "EURCHF": "EUR/CHF",
                      "USDMXN": "USD/MXN", "USDBRL": "USD/BRL", "XAGUSD": "XAG/USD",
                      "SOLUSD": "SOL/USD", "XRPUSD": "XRP/USD", "DOGEUSD": "DOGE/USD",
                      "ADAUSD": "ADA/USD", "LTCUSD": "LTC/USD"}
TWELVEDATA_INTERVALS = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min",
                        "1h": "1h", "4h": "4h", "1d": "1day"}


def _get_json(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 IQ-NEXUS-Market/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def fetch_coinbase(asset: str, timeframe: str) -> list[dict]:
    """Candles públicos em tempo real da Coinbase Exchange (cripto, sem chave)."""
    granularity, factor = COINBASE_GRANULARITY[timeframe]
    product = COINBASE_PRODUCTS[asset]
    rows = _get_json(f"https://api.exchange.coinbase.com/products/{product}/candles?granularity={granularity}")
    candles = [{"time": int(r[0]), "open": float(r[3]), "high": float(r[2]), "low": float(r[1]),
                "close": float(r[4]), "volume": float(r[5])} for r in reversed(rows)]
    return aggregate(candles, factor) if factor > 1 else candles


def fetch_twelvedata(asset: str, timeframe: str, api_key: str) -> list[dict]:
    """Candles da Twelve Data (forex/ouro/cripto) usando a chave do usuário."""
    symbol = urllib.parse.quote(TWELVEDATA_SYMBOLS[asset], safe="")
    url = (f"https://api.twelvedata.com/time_series?symbol={symbol}"
           f"&interval={TWELVEDATA_INTERVALS[timeframe]}&outputsize=300&timezone=UTC&apikey={api_key}")
    payload = _get_json(url)
    if payload.get("status") != "ok" or not payload.get("values"):
        raise RuntimeError(f"Twelve Data: {payload.get('message', 'sem dados')}")
    from datetime import datetime, timezone
    candles = []
    for row in reversed(payload["values"]):
        ts = int(datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())             if " " in row["datetime"] else int(datetime.strptime(row["datetime"], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
        candles.append({"time": ts, "open": float(row["open"]), "high": float(row["high"]),
                        "low": float(row["low"]), "close": float(row["close"]),
                        "volume": float(row.get("volume") or 0)})
    return candles


def fetch_candles(asset: str, timeframe: str, *, force: bool = False) -> list[dict]:
    asset = asset.upper().replace("/", "")
    if asset not in YAHOO_SYMBOLS:
        raise ValueError(f"Ativo não suportado: {asset}")
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"Timeframe não suportado: {timeframe}")
    key = (asset, timeframe)
    cached = _cache.get(key)
    ttl = TWELVEDATA_CACHE_SECONDS if asset not in COINBASE_PRODUCTS and os.environ.get("TWELVEDATA_API_KEY", "").strip() else CACHE_SECONDS
    if cached and not force and time.time() - cached[0] < ttl:
        return cached[1]

    # Fontes em tempo real primeiro; Yahoo como reserva.
    api_key = os.environ.get("TWELVEDATA_API_KEY", "").strip()
    attempts = []
    if asset in COINBASE_PRODUCTS:
        attempts.append(("Coinbase", lambda: fetch_coinbase(asset, timeframe)))
    if api_key:
        attempts.append(("Twelve Data", lambda: fetch_twelvedata(asset, timeframe, api_key)))
    for source_name, loader in attempts:
        try:
            candles = loader()
            if len(candles) >= 35:
                _cache[key] = (time.time(), candles)
                _sources[key] = source_name
                return candles
        except Exception:
            continue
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
    _sources[key] = "Yahoo Finance"
    return candles


def analyze(asset: str, timeframe: str = "5m", candles: list[dict] | None = None,
            use_filters: bool = True) -> Analysis:
    candles = candles or fetch_candles(asset, timeframe)
    closes = [c["close"] for c in candles]
    price = closes[-1]
    rsi_value = rsi(closes)
    macd_value, signal_value, hist = macd(closes)
    upper, middle, lower = bollinger(closes)
    ema_fast, ema_slow = ema(closes, 9)[-1], ema(closes, 21)[-1]

    # Estratégia híbrida, escolhida por backtest em 2026-12-22:
    # forex/ouro revertem à média (53% no backtest); cripto segue tendência.
    is_crypto = asset.upper() in COINBASE_PRODUCTS or asset.upper() in ("US500", "NAS100", "US30")
    score, reasons = 0, []
    if is_crypto:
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
    else:
        pct_b = (price - lower) / (upper - lower) if upper > lower else 0.5
        if pct_b <= 0:
            score += 3; reasons.append("Preço abaixo da banda inferior de Bollinger (esticado para baixo, tende a voltar à média)")
        elif pct_b >= 1:
            score -= 3; reasons.append("Preço acima da banda superior de Bollinger (esticado para cima, tende a voltar à média)")
        elif pct_b <= 0.15:
            score += 2; reasons.append("Preço perto da banda inferior de Bollinger")
        elif pct_b >= 0.85:
            score -= 2; reasons.append("Preço perto da banda superior de Bollinger")
        if rsi_value <= 28:
            score += 2; reasons.append(f"RSI em {rsi_value:.1f}, sobrevenda forte")
        elif rsi_value >= 72:
            score -= 2; reasons.append(f"RSI em {rsi_value:.1f}, sobrecompra forte")
        elif rsi_value <= 38:
            score += 1; reasons.append(f"RSI em {rsi_value:.1f}, região de sobrevenda")
        elif rsi_value >= 62:
            score -= 1; reasons.append(f"RSI em {rsi_value:.1f}, região de sobrecompra")
        if score == 0:
            reasons.append("Preço perto da média, sem esticamento: sem sinal de reversão")

    direction = "COMPRA" if score >= 3 else "VENDA" if score <= -3 else "NEUTRO"
    adx_value = adx(candles)
    ema50 = ema(closes, 50)[-1] if len(closes) >= 50 else middle
    trend = "alta" if price > ema50 else "baixa" if price < ema50 else "lateral"
    confluence = higher_trend(candles, timeframe)
    if use_filters and is_crypto and direction != "NEUTRO":
        label = HIGHER_LABEL.get(timeframe, "maior")
        blocked = None
        if adx_value < float(os.environ.get('ADX_MIN', '18')):
            blocked = f"ADX {adx_value:.0f}: mercado lateral, sinal filtrado"
        elif direction == "COMPRA" and confluence == "baixa":
            blocked = f"Timeframe {label} em baixa: compra contra a tendência maior, sinal filtrado"
        elif direction == "VENDA" and confluence == "alta":
            blocked = f"Timeframe {label} em alta: venda contra a tendência maior, sinal filtrado"
        elif direction == "COMPRA" and trend == "baixa":
            blocked = "Preço abaixo da EMA 50: compra contra a tendência, sinal filtrado"
        elif direction == "VENDA" and trend == "alta":
            blocked = "Preço acima da EMA 50: venda contra a tendência, sinal filtrado"
        if blocked:
            reasons.append(blocked)
            direction = "NEUTRO"
        else:
            reasons.append(f"Confluência: {label} em {confluence}, ADX {adx_value:.0f} (tendência presente)")
    confidence = "alta" if abs(score) >= 5 else "média" if abs(score) >= 3 else "baixa"
    return Analysis(
        asset=asset.upper(), timeframe=timeframe, price=price, candle_time=candles[-1]["time"],
        rsi=rsi_value, macd=macd_value, macd_signal=signal_value, macd_histogram=hist,
        bollinger_upper=upper, bollinger_middle=middle, bollinger_lower=lower,
        ema_fast=ema_fast, ema_slow=ema_slow, score=score, direction=direction,
        confidence=confidence, reasons=reasons, candles=candles,
        source=_sources.get((asset.upper(), timeframe), "Yahoo Finance"),
        adx=adx_value, trend=trend, confluence=confluence,
    )


def supported_assets() -> list[str]:
    return sorted(YAHOO_SYMBOLS)
