"""
Router do Bot - controla start/stop e retorna status/saldo
A lógica de trading fica num thread separado por usuário
"""

import asyncio
import threading
import logging
from fastapi import APIRouter, Depends, HTTPException
from core.database import Database
from core.security import verify_token

router = APIRouter()

# Guarda instâncias de bot por user_id
_bot_threads: dict[int, threading.Thread] = {}
_bot_running: dict[int, bool] = {}
_bot_logs: dict[int, list] = {}
_bot_balance: dict[int, float] = {}


def _add_log(user_id: int, msg: str):
    if user_id not in _bot_logs:
        _bot_logs[user_id] = []
    _bot_logs[user_id].append(msg)
    if len(_bot_logs[user_id]) > 200:
        _bot_logs[user_id] = _bot_logs[user_id][-200:]


def _bot_worker(user_id: int, config: dict):
    """
    Thread worker que roda o bot IQ Option.
    Substitua o bloco '# --- LÓGICA DE TRADING ---' pela lógica real
    usando iqoptionapi conforme o código original.
    """
    import time
    _add_log(user_id, "🚀 Bot iniciado")
    _bot_running[user_id] = True

    try:
        # --- CONEXÃO IQ OPTION ---
        # from iqoptionapi.stable_api import IQ_Option
        # iq = IQ_Option(config['broker']['email'], config['broker']['password'])
        # check, reason = iq.connect()
        # if not check:
        #     _add_log(user_id, f"❌ Falha na conexão: {reason}")
        #     return
        # _add_log(user_id, "✅ Conectado à IQ Option")
        # _bot_balance[user_id] = iq.get_balance()

        # Simulação para desenvolvimento
        _bot_balance[user_id] = 1000.00
        _add_log(user_id, f"✅ Conectado | Saldo: ${_bot_balance[user_id]:.2f}")

        assets = config["strategy"].get("assets", ["EURUSD"])
        timeframe = config["strategy"].get("timeframe", "1m")

        while _bot_running.get(user_id, False):
            # --- LÓGICA DE TRADING ---
            # Aqui entra a lógica do IQOptionBotCore do código original:
            # 1. Buscar candles: iq.get_candles(asset, tf, 100, time.time())
            # 2. Calcular indicadores: RSI, MACD, Bollinger via ta/pandas
            # 3. Gerar sinal
            # 4. Executar operação: iq.buy(amount, asset, direction, duration)
            # 5. Verificar resultado e salvar no DB

            _add_log(user_id, f"🔍 Analisando {', '.join(assets)} | TF: {timeframe}")
            time.sleep(30)  # Intervalo entre análises

    except Exception as e:
        _add_log(user_id, f"❌ Erro: {str(e)}")
        logging.exception(f"Erro no bot do user {user_id}: {e}")
    finally:
        _bot_running[user_id] = False
        _add_log(user_id, "🛑 Bot parado")


@router.post("/start")
def start_bot(user=Depends(verify_token)):
    user_id = user["user_id"]
    if _bot_running.get(user_id):
        raise HTTPException(status_code=400, detail="Bot já está rodando")

    config = Database.get_config(user_id)
    if not config:
        raise HTTPException(status_code=400, detail="Configure o bot antes de iniciar")

    t = threading.Thread(target=_bot_worker, args=(user_id, config), daemon=True)
    _bot_threads[user_id] = t
    t.start()
    return {"message": "Bot iniciado com sucesso"}


@router.post("/stop")
def stop_bot(user=Depends(verify_token)):
    user_id = user["user_id"]
    _bot_running[user_id] = False
    return {"message": "Bot parado"}


@router.get("/status")
def bot_status(user=Depends(verify_token)):
    user_id = user["user_id"]
    return {
        "running": _bot_running.get(user_id, False),
        "balance": _bot_balance.get(user_id, 0.0),
        "logs": _bot_logs.get(user_id, [])[-50:],  # últimas 50 linhas
    }
