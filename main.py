"""
IQ Option Bot - Backend FastAPI
Hospede no Render.com ou Railway.app (plano gratuito)
"""

from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import uvicorn

from routers import auth, bot, config, operations
from core.database import Database
from core.security import verify_token

app = FastAPI(
    title="IQ Option Bot API",
    description="Bot de sinais para IQ Option com análise técnica",
    version="1.0.0"
)

# CORS - permite o frontend no GitHub Pages acessar a API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Em produção: coloque a URL do seu GitHub Pages
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routers
app.include_router(auth.router,       prefix="/api/auth",       tags=["Auth"])
app.include_router(bot.router,        prefix="/api/bot",        tags=["Bot"])
app.include_router(config.router,     prefix="/api/config",     tags=["Config"])
app.include_router(operations.router, prefix="/api/operations", tags=["Operations"])


@app.on_event("startup")
async def startup():
    Database.init_db()


@app.get("/")
def root():
    return {"status": "online", "message": "IQ Option Bot API rodando!"}


@app.get("/api/health")
def health():
    return {"status": "healthy"}


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
