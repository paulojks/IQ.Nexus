from fastapi import APIRouter, Depends
from core.database import Database
from core.security import verify_token

router = APIRouter()


@router.get("/")
def list_operations(limit: int = 50, user=Depends(verify_token)):
    return Database.get_operations(user["user_id"], limit)


@router.get("/stats")
def get_stats(user=Depends(verify_token)):
    return Database.get_stats(user["user_id"])
