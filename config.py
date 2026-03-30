from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from core.database import Database
from core.security import verify_token

router = APIRouter()


class MartingaleConfig(BaseModel):
    enabled: bool = False
    factor: float = 2.0
    max_steps: int = 2
    initial_amount: float = 1.0


class StrategyConfig(BaseModel):
    assets: List[str] = ["EURUSD", "GBPUSD", "USDJPY"]
    timeframe: str = "1m"
    indicators: List[str] = ["rsi", "macd", "bollinger"]
    operation_duration: int = 5
    max_concurrent_operations: int = 1
    martingale: MartingaleConfig = MartingaleConfig()


class TelegramConfig(BaseModel):
    token: str = ""
    chat_id: str = ""


class BrokerConfig(BaseModel):
    email: str = ""
    password: str = ""


class SaveConfigRequest(BaseModel):
    telegram: TelegramConfig
    broker: BrokerConfig
    strategy: StrategyConfig


@router.get("/")
def get_config(user=Depends(verify_token)):
    config = Database.get_config(user["user_id"])
    if not config:
        # Retorna config padrão
        return {
            "telegram": {"token": "", "chat_id": ""},
            "broker": {"email": "", "password": ""},
            "strategy": {
                "assets": ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD"],
                "timeframe": "1m",
                "indicators": ["rsi", "macd", "bollinger"],
                "operation_duration": 5,
                "max_concurrent_operations": 1,
                "martingale": {"enabled": False, "factor": 2.0, "max_steps": 2, "initial_amount": 1.0}
            }
        }
    return config


@router.post("/")
def save_config(body: SaveConfigRequest, user=Depends(verify_token)):
    config_dict = body.dict()
    Database.save_config(user["user_id"], config_dict)
    return {"message": "Configurações salvas com sucesso"}
