from fastapi import FastAPI

app = FastAPI()


@app.get("/users/{user_id}/orders")
def orders(user_id: str) -> list:
    return []
