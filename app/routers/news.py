from fastapi import APIRouter

from app.services import news_feed

router = APIRouter()


@router.get("/api/news")
def get_news(limit: int = 5):
    cache = news_feed.get_cache()
    return {"items": cache["items"][:limit], "updated_at": cache["updated_at"]}
