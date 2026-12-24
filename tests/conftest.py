import os
import tempfile

# Set the environment BEFORE the app is imported: temporary SQLite database, no network
_dir = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_dir}/test.db"
os.environ["JWT_SECRET"] = "test-secret-" + "x" * 40
os.environ.pop("ENFORCE_HOURS", None)

import json  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from scripts import seed  # noqa: E402,F401  (creates tables and loads the dataset)
from app.main import app  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "data"
RESTAURANTS = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))}
DISHES = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def make_user(client, **profile):
    body = {"diet": "veg", "allergens": [], "city": "Hyderabad", "budget": 500, **profile}
    token = client.post("/api/eval/token", json=body).json()["token"]
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def user(client):
    return make_user(client)
