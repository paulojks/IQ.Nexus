from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, EmailStr
from core.database import Database
from core.security import create_token

router = APIRouter()


class RegisterRequest(BaseModel):
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/register")
def register(body: RegisterRequest):
    if len(body.password) < 6:
        raise HTTPException(status_code=400, detail="Senha deve ter no mínimo 6 caracteres")
    user_id = Database.create_user(body.email, body.password)
    if not user_id:
        raise HTTPException(status_code=400, detail="Email já cadastrado")
    token = create_token(user_id, body.email)
    return {"token": token, "user_id": user_id, "email": body.email}


@router.post("/login")
def login(body: LoginRequest):
    user_id = Database.authenticate_user(body.email, body.password)
    if not user_id:
        raise HTTPException(status_code=401, detail="Email ou senha incorretos")
    token = create_token(user_id, body.email)
    return {"token": token, "user_id": user_id, "email": body.email}
