import os

import psycopg
import redis
from fastapi import FastAPI

app = FastAPI()
cache = redis.Redis.from_url(os.environ["REDIS_URL"])


@app.get("/orders/count")
def order_count() -> dict[str, int]:
    cached = cache.get("orders:count")
    if cached is not None:
        return {"count": int(cached)}
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        count = conn.execute("SELECT count(*) FROM orders").fetchone()[0]
    cache.set("orders:count", count, ex=30)
    return {"count": count}
