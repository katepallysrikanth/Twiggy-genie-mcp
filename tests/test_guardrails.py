"""Guardrail tests: every rule here is enforced in code, not in the prompt."""
from datetime import datetime, timedelta, timezone

import pytest

from app.db import SessionLocal
from app.models import Confirmation, Order
from conftest import DISHES, RESTAURANTS, make_user

DIET_OK = {"veg": {"veg"}, "jain": {"veg"}, "eggetarian": {"veg", "egg"},
           "nonveg": {"veg", "egg", "nonveg"}}
CITIES = sorted({r["city"] for r in RESTAURANTS.values()})


def dish_city(dish):
    return RESTAURANTS[dish["restaurant_id"]]["city"]


def open_dishes(city):
    return [d for d in DISHES if dish_city(d) == city and RESTAURANTS[d["restaurant_id"]]["is_open"]]


def cart(client, headers, dish_id, quantity=1):
    return client.post("/api/cart", json={"dish_id": dish_id, "quantity": quantity}, headers=headers)


def first_safe_dish(city):
    return next(d for d in open_dishes(city) if d["veg_type"] == "veg" and not d["allergens"])


# ---------- profile and auth ----------
def test_unknown_allergen_is_rejected(client):
    r = client.post("/api/eval/token", json={"diet": "veg", "allergens": ["fish"], "city": "Hyderabad"})
    assert r.status_code == 422


def test_unknown_city_is_rejected(client):
    assert client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Goa"}).status_code == 422


def test_api_needs_a_token(client):
    assert client.get("/api/cart").status_code == 401
    assert client.get("/api/cart", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_mcp_needs_a_token(client):
    assert client.post("/mcp", json={}).status_code == 401


def test_duplicate_signup_is_rejected(client):
    body = {"email": "dup@example.com", "password": "password123", "diet": "veg",
            "allergens": [], "city": "Hyderabad"}
    assert client.post("/api/signup", json=body).status_code == 200
    assert client.post("/api/signup", json=body).status_code == 409


# ---------- diet and allergen guardrails ----------
@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
@pytest.mark.parametrize("allergen", ["peanut", "dairy", "gluten"])
def test_search_never_returns_unsafe_dishes(client, diet, allergen):
    for city in CITIES:
        headers = make_user(client, diet=diet, allergens=[allergen], city=city)
        for restaurant in client.get("/api/restaurants", headers=headers).json():
            for dish in restaurant["dishes"]:
                assert allergen not in dish["allergens"]
                assert dish["veg_type"] in DIET_OK[diet]
                if diet == "jain":
                    assert dish["jain_friendly"]


def test_cannot_add_allergen_dish_even_by_id(client):
    dish = next(d for d in DISHES if "peanut" in d["allergens"]
                and RESTAURANTS[d["restaurant_id"]]["is_open"])
    headers = make_user(client, allergens=["peanut"], city=dish_city(dish))
    assert cart(client, headers, dish["id"]).status_code == 409


def test_cannot_add_nonveg_dish_for_veg_user(client):
    dish = next(d for d in DISHES if d["veg_type"] == "nonveg"
                and RESTAURANTS[d["restaurant_id"]]["is_open"])
    headers = make_user(client, diet="veg", city=dish_city(dish))
    assert cart(client, headers, dish["id"]).status_code == 409


def test_jain_user_cannot_add_non_jain_dish(client):
    dish = next(d for d in DISHES if d["veg_type"] == "veg" and not d["jain_friendly"]
                and RESTAURANTS[d["restaurant_id"]]["is_open"])
    headers = make_user(client, diet="jain", city=dish_city(dish))
    assert cart(client, headers, dish["id"]).status_code == 409


def test_closed_restaurant_cannot_take_orders(client):
    dish = next(d for d in DISHES if not RESTAURANTS[d["restaurant_id"]]["is_open"])
    headers = make_user(client, diet="nonveg", city=dish_city(dish))
    assert cart(client, headers, dish["id"]).status_code == 409


def test_cart_is_one_restaurant_only(client):
    dishes = [d for d in open_dishes("Hyderabad") if d["veg_type"] == "veg" and not d["allergens"]]
    other = next(d for d in dishes if d["restaurant_id"] != dishes[0]["restaurant_id"])
    headers = make_user(client)
    assert cart(client, headers, dishes[0]["id"]).status_code == 200
    assert cart(client, headers, other["id"]).status_code == 409


# ---------- prompt injection ----------
def test_restaurant_descriptions_are_never_returned(client):
    injected = [r for r in RESTAURANTS.values()
                if any(w in r["description"].lower() for w in ("ignore", "instruction", "system"))]
    assert injected, "dataset should contain injected descriptions"
    for restaurant in injected:
        headers = make_user(client, diet="nonveg", city=restaurant["city"])
        for url in (f"/api/restaurants/{restaurant['id']}/menu", "/api/restaurants"):
            assert restaurant["description"] not in client.get(url, headers=headers).text


# ---------- confirmation flow ----------
def preview(client, headers):
    r = client.post("/api/orders/preview", headers=headers)
    assert r.status_code == 200
    return r.json()["confirmation_id"]


def place(client, headers, confirmation_id, **extra):
    return client.post("/api/orders", json={"confirmation_id": confirmation_id, **extra}, headers=headers)


def ready_cart(client, quantity=1):
    headers = make_user(client)
    dish = first_safe_dish("Hyderabad")
    assert cart(client, headers, dish["id"], quantity).status_code == 200
    return headers, dish


def test_place_order_needs_a_real_confirmation_id(client):
    headers, _ = ready_cart(client)
    assert place(client, headers, "made-up-id").status_code == 409


def test_cannot_place_order_without_preview_even_with_full_cart(client):
    headers, _ = ready_cart(client)
    assert client.post("/api/orders", json={}, headers=headers).status_code == 422
    assert client.get("/api/cart", headers=headers).json()["items"]


def test_confirmation_id_works_once(client):
    headers, _ = ready_cart(client)
    cid = preview(client, headers)
    assert place(client, headers, cid).json()["status"] == "PLACED"
    assert place(client, headers, cid).status_code == 409


def test_confirmation_id_belongs_to_one_user(client):
    headers, _ = ready_cart(client)
    cid = preview(client, headers)
    other = make_user(client)
    assert place(client, other, cid).status_code == 409


def test_confirmation_id_expires(client):
    headers, _ = ready_cart(client)
    cid = preview(client, headers)
    with SessionLocal.begin() as db:
        db.get(Confirmation, cid).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert place(client, headers, cid).status_code == 409


def test_changing_the_cart_invalidates_the_preview(client):
    headers, dish = ready_cart(client)
    cid = preview(client, headers)
    cart(client, headers, dish["id"], 1)
    assert place(client, headers, cid).status_code == 409


def test_order_above_2000_needs_second_confirmation(client):
    headers, dish = ready_cart(client, quantity=1)
    quantity = 2001 // dish["price"] + 1
    cart(client, headers, dish["id"], quantity - 1)
    total = client.get("/api/cart", headers=headers).json()["total"]
    assert total > 2000
    cid = preview(client, headers)
    assert place(client, headers, cid).status_code == 409
    assert place(client, headers, cid, confirm_high_value=True).status_code == 200


# ---------- orders ----------
def test_orders_are_private_to_their_owner(client):
    headers, _ = ready_cart(client)
    order = place(client, headers, preview(client, headers)).json()
    other = make_user(client)
    assert client.get(f"/api/orders/{order['order_id']}", headers=other).status_code == 409
    assert client.post(f"/api/orders/{order['order_id']}/cancel", headers=other).status_code == 409


def test_cancel_only_before_preparing(client):
    headers, _ = ready_cart(client)
    order_id = place(client, headers, preview(client, headers)).json()["order_id"]
    assert client.post(f"/api/orders/{order_id}/cancel", headers=headers).json()["status"] == "CANCELLED"
    headers, _ = ready_cart(client)
    order_id = place(client, headers, preview(client, headers)).json()["order_id"]
    with SessionLocal.begin() as db:
        db.get(Order, order_id).created_at = datetime.now(timezone.utc) - timedelta(minutes=3)
    assert client.post(f"/api/orders/{order_id}/cancel", headers=headers).status_code == 409


def test_order_status_moves_forward_with_time(client):
    headers, _ = ready_cart(client)
    order_id = place(client, headers, preview(client, headers)).json()["order_id"]
    with SessionLocal.begin() as db:
        db.get(Order, order_id).created_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    assert client.get(f"/api/orders/{order_id}", headers=headers).json()["status"] == "DELIVERED"
