import os

from fastapi import FastAPI

app = FastAPI()
LOG_LEVEL = os.getenv("LOG_LEVEL", "info")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
