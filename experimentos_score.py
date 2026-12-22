"""Experimentos de reformulação do score, medidos no backtest antes de publicar."""
import json
import os
from market import adx, aggregate, bollinger, ema, fetch_candles, higher_trend, macd, rsi

ASSETS = ["EURUSD", "GBPUSD", "USDJPY", "BTCUSD", "ETHUSD", "XAUUSD"]
TIMEFRAMES = ["5m", "15m", "1h"]
CACHE_FILE = "/tmp/iq_candles_cache.json"


def load() -> dict:
    if os.path.exists(CACHE_FILE):
        return json.load(open(CACHE_FILE))
    data = {}
    for asset in ASSETS:
        for tf in TIMEFRAMES:
            data[f"{asset}|{tf}"] = fetch_candles(asset, tf, force=True)
            print("baixado", asset, tf, len(data[f"{asset}|{tf}"]))
    json.dump(data, open(CACHE_FILE, "w"))
    return data


def features(candles: list[dict], timeframe: str) -> dict:
    closes = [c["close"] for c in candles]
    price = closes[-1]
    ema9, ema21, ema50 = ema(closes, 9)[-1], ema(closes, 21)[-1], ema(closes, 50)[-1]
    _, _, hist = macd(closes)
    _, _, hist_prev = macd(closes[:-1])
    upper, middle, lower = bollinger(closes)
    pct_b = (price - lower) / (upper - lower) if upper > lower else 0.5
    return {
        "price": price, "ema9": ema9, "ema21": ema21, "ema50": ema50,
        "hist": hist, "hist_rising": hist > hist_prev,
        "rsi": rsi(closes), "pct_b": pct_b,
        "adx": adx(candles), "higher": higher_trend(candles, timeframe),
        "ret1": closes[-1] / closes[-2] - 1 if len(closes) > 1 else 0,
        "ret5": closes[-1] / closes[-6] - 1 if len(closes) > 5 else 0,
    }


def sign(x: float) -> int:
    return 1 if x > 0 else -1 if x < 0 else 0


def variant_atual(f: dict) -> int:
    s = 0
    s += 2 * sign(f["ema9"] - f["ema21"])
    s += 2 * sign(f["hist"])
    if 55 <= f["rsi"] < 70: s += 1
    elif 30 < f["rsi"] <= 45: s -= 1
    elif f["rsi"] >= 70: s -= 1
    elif f["rsi"] <= 30: s += 1
    s += 1 if f["pct_b"] > 0.5 else -1
    if f["pct_b"] >= 1: s -= 1
    elif f["pct_b"] <= 0: s += 1
    return s


def variant_enxuta(f: dict) -> int:
    """Sem redundância: tendência (1 voto), momentum (1), RSI (1)."""
    s = 0
    s += 2 * sign(f["ema9"] - f["ema50"])          # tendência única
    s += 2 if f["hist"] > 0 and f["hist_rising"] else -2 if f["hist"] < 0 and not f["hist_rising"] else sign(f["hist"])
    if 52 <= f["rsi"] < 68: s += 1
    elif 32 < f["rsi"] <= 48: s -= 1
    elif f["rsi"] >= 72: s -= 2
    elif f["rsi"] <= 28: s += 2
    return s


def variant_regime(f: dict) -> int:
    """Tendência forte: segue. Lateral: reversão à média (Bollinger/RSI)."""
    if f["adx"] >= 22:
        s = 2 * sign(f["ema9"] - f["ema21"]) + 2 * sign(f["hist"])
        s += 1 if f["pct_b"] > 0.5 else -1
        return s
    s = 0
    if f["pct_b"] <= 0.05: s += 3
    elif f["pct_b"] >= 0.95: s -= 3
    elif f["pct_b"] <= 0.2: s += 2
    elif f["pct_b"] >= 0.8: s -= 2
    if f["rsi"] <= 30: s += 2
    elif f["rsi"] >= 70: s -= 2
    return s


def variant_momentum(f: dict) -> int:
    """Só momentum de preço + MACD acelerando."""
    s = 0
    s += 2 * sign(f["ret5"])
    s += 2 if f["hist"] > 0 and f["hist_rising"] else -2 if f["hist"] < 0 and not f["hist_rising"] else 0
    s += sign(f["ema9"] - f["ema21"])
    if f["rsi"] >= 75: s -= 2
    elif f["rsi"] <= 25: s += 2
    return s


def variant_reversao(f: dict) -> int:
    """Reversão à média pura."""
    s = 0
    if f["pct_b"] <= 0: s += 3
    elif f["pct_b"] >= 1: s -= 3
    elif f["pct_b"] <= 0.15: s += 2
    elif f["pct_b"] >= 0.85: s -= 2
    if f["rsi"] <= 28: s += 2
    elif f["rsi"] >= 72: s -= 2
    elif f["rsi"] <= 38: s += 1
    elif f["rsi"] >= 62: s -= 1
    return s


VARIANTS = {"atual": variant_atual, "enxuta": variant_enxuta, "regime": variant_regime,
            "momentum": variant_momentum, "reversao": variant_reversao}


def filtered(f: dict, direction: int) -> bool:
    if f["adx"] < 18:
        return True
    if direction > 0 and (f["higher"] == "baixa" or f["price"] < f["ema50"]):
        return True
    if direction < 0 and (f["higher"] == "alta" or f["price"] > f["ema50"]):
        return True
    return False


def evaluate(data: dict, use_filters: bool) -> dict:
    # results[variant][threshold][horizon] = [wins, total]
    results = {v: {t: {h: [0, 0] for h in (1, 3)} for t in (3, 4, 5)} for v in VARIANTS}
    for key, candles in data.items():
        asset, tf = key.split("|")
        last = {(v, t, h): -10**9 for v in VARIANTS for t in (3, 4, 5) for h in (1, 3)}
        for i in range(80, len(candles) - 3):
            f = features(candles[: i + 1], tf)
            for name, fn in VARIANTS.items():
                score = fn(f)
                direction = 1 if score >= 3 else -1 if score <= -3 else 0
                if not direction:
                    continue
                if use_filters and name != "reversao" and filtered(f, direction):
                    continue
                if use_filters and name == "regime" and f["adx"] < 22 and filtered(f, direction):
                    pass  # reversão em lateral não usa filtro de tendência
                for t in (3, 4, 5):
                    if abs(score) < t:
                        continue
                    for h in (1, 3):
                        if i - last[(name, t, h)] < h:
                            continue
                        change = candles[i + h]["close"] - f["price"]
                        if change == 0:
                            continue
                        last[(name, t, h)] = i
                        results[name][t][h][1] += 1
                        if (change > 0) == (direction > 0):
                            results[name][t][h][0] += 1
    return results


def report(title: str, results: dict) -> None:
    print(f"\n=== {title} ===")
    for name in VARIANTS:
        cells = []
        for t in (3, 5):
            for h in (1, 3):
                wins, total = results[name][t][h]
                rate = f"{wins / total * 100:.1f}%" if total else "—"
                cells.append(f"s>={t} val{h}: {rate} ({total})")
        print(f"{name:10s} " + " | ".join(cells))


if __name__ == "__main__":
    data = load()
    report("SEM filtros", evaluate(data, use_filters=False))
    report("COM confluência+ADX/EMA50", evaluate(data, use_filters=True))
