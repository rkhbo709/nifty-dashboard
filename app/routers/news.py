from fastapi import APIRouter

from app.services import news_feed

router = APIRouter()


@router.get("/api/news")
def get_news():
    cache = news_feed.get_cache()
    return {"items": cache["items"], "updated_at": cache["updated_at"]}
