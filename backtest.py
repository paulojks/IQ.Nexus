"""Backtest da regra atual de sinais do IQ.NEXUS.

Para cada ativo/timeframe, anda candle a candle usando só o passado,
gera o sinal quando |score| >= limiar e confere o preço após o horizonte
(validade). Cooldown igual ao horizonte, como no monitor.
Uso: python3 backtest.py [ativos separados por vírgula]
"""
import os
import sys
from market import analyze, fetch_candles

ASSETS = (sys.argv[1].split(",") if len(sys.argv) > 1
          else ["EURUSD", "GBPUSD", "USDJPY", "BTCUSD", "ETHUSD", "XAUUSD"])
TIMEFRAMES = ["5m", "15m", "1h"]
THRESHOLDS = [3, 4, 5]
HORIZONS = [1, 3, 6]  # candles de validade


def run(asset: str, timeframe: str) -> dict:
    candles = fetch_candles(asset, timeframe, force=True)
    results = {(t, h): [0, 0] for t in THRESHOLDS for h in HORIZONS}  # wins, total
    last_signal = {(t, h): -10**9 for t in THRESHOLDS for h in HORIZONS}
    warmup = 60
    for i in range(warmup, len(candles) - max(HORIZONS)):
        window = candles[: i + 1]
        a = analyze(asset, timeframe, candles=window, use_filters=os.environ.get('FILTERS','1')=='1')
        if a.direction == "NEUTRO":
            continue
        for t in THRESHOLDS:
            if abs(a.score) < t:
                continue
            for h in HORIZONS:
                if i - last_signal[(t, h)] < h:
                    continue
                last_signal[(t, h)] = i
                exit_price = candles[i + h]["close"]
                change = exit_price - a.price
                if change == 0:
                    continue  # empate não conta (comum no forex de timeframe curto)
                won = change > 0 if a.direction == "COMPRA" else change < 0
                results[(t, h)][1] += 1
                if won:
                    results[(t, h)][0] += 1
    return {"candles": len(candles), "results": results}


def main() -> None:
    totals = {(t, h): [0, 0] for t in THRESHOLDS for h in HORIZONS}
    for asset in ASSETS:
        for tf in TIMEFRAMES:
            try:
                out = run(asset, tf)
            except Exception as exc:
                print(f"{asset} {tf}: erro {exc}")
                continue
            print(f"\n{asset} {tf} ({out['candles']} candles)")
            for t in THRESHOLDS:
                cells = []
                for h in HORIZONS:
                    wins, total = out["results"][(t, h)]
                    totals[(t, h)][0] += wins
                    totals[(t, h)][1] += total
                    rate = f"{wins / total * 100:.1f}%" if total else "—"
                    cells.append(f"validade {h} candle(s): {rate} ({wins}/{total})")
                print(f"  score>={t}: " + " | ".join(cells))
    print("\n=== TOTAL GERAL ===")
    for t in THRESHOLDS:
        cells = []
        for h in HORIZONS:
            wins, total = totals[(t, h)]
            rate = f"{wins / total * 100:.1f}%" if total else "—"
            cells.append(f"validade {h}: {rate} ({wins}/{total})")
        print(f"score>={t}: " + " | ".join(cells))


if __name__ == "__main__":
    main()
