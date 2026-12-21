import json
from pathlib import Path

from sqlalchemy import func, select

from app.db import Base, SessionLocal, engine
from app.models import Dish, Restaurant

DATA = Path(__file__).resolve().parent.parent / "data"


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


Base.metadata.create_all(engine)
with SessionLocal.begin() as db:
    if db.scalar(select(func.count()).select_from(Restaurant)):
        print("Already seeded")
    else:
        db.add_all(Restaurant(**r) for r in load("restaurants.json"))
        db.flush()
        db.add_all(Dish(**d) for d in load("dishes.json"))
        print("Seeded")
with SessionLocal() as db:
    for model in (Restaurant, Dish):
        print(model.__tablename__, db.scalar(select(func.count()).select_from(model)))
