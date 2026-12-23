"""Shared business rules. The REST API and the MCP server both call these."""
import math
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select

from .models import Dish, Restaurant, User

IST = timezone(timedelta(hours=5, minutes=30))
SPEED_KMPH = 20  # assumed average delivery speed
DIET_TYPES = {"veg": {"veg"}, "jain": {"veg"}, "eggetarian": {"veg", "egg"},
              "nonveg": {"veg", "egg", "nonveg"}}


def is_open(r: Restaurant, now: datetime | None = None) -> bool:
    if not r.is_open:
        return False
    if os.getenv("ENFORCE_HOURS") != "1":  # default: trust the dataset's is_open flag
        return True
    start, end = r.open_hours.split("-")
    time = (now or datetime.now(IST)).astimezone(IST).strftime("%H:%M")
    if start < end:
        return start <= time < end
    return time >= start or time < end  # open past midnight


def travel_minutes(user: User, r: Restaurant) -> int:
    """Straight-line (haversine) distance turned into minutes."""
    lat1, lng1, lat2, lng2 = map(math.radians, (user.lat, user.lng, r.lat, r.lng))
    a = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    km = 2 * 6371 * math.asin(math.sqrt(a))
    return math.ceil(km / SPEED_KMPH * 60)


def is_safe(user: User, dish: Dish) -> bool:
    """Diet and allergen guardrail."""
    if dish.veg_type not in DIET_TYPES[user.diet]:
        return False
    if user.diet == "jain" and not dish.jain_friendly:
        return False
    return not set(dish.allergens) & set(user.allergens)


def dish_view(dish: Dish, travel: int) -> dict:
    return {"dish_id": dish.id, "name": dish.name, "price": dish.price,
            "veg_type": dish.veg_type, "jain_friendly": dish.jain_friendly,
            "spice_level": dish.spice_level, "allergens": dish.allergens,
            "rating": dish.rating, "eta_minutes": dish.prep_minutes + travel}


def restaurant_view(r: Restaurant, travel: int) -> dict:
    # description is left out on purpose: it is untrusted text
    return {"restaurant_id": r.id, "name": r.name, "cuisine": r.cuisine,
            "rating": r.rating, "open_now": is_open(r), "travel_minutes": travel}


def search(db, user: User, query=None, cuisine=None, veg_only=False, max_price=None,
           min_rating=None, min_spice=None, max_eta=None, limit=10) -> list[dict]:
    stmt = (select(Restaurant, Dish).join(Dish, Dish.restaurant_id == Restaurant.id)
            .where(Restaurant.city == user.city))
    if cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine) == cuisine.lower())
    for word in (query or "").split():  # every word must match a dish, restaurant or cuisine
        if len(word) > 3 and word.lower().endswith("s"):
            word = word[:-1]  # so "biryanis" also matches "Biryani"
        stmt = stmt.where(or_(Dish.name.icontains(word, autoescape=True),
                              Restaurant.name.icontains(word, autoescape=True),
                              Restaurant.cuisine.icontains(word, autoescape=True)))
    if veg_only:
        stmt = stmt.where(Dish.veg_type == "veg")
    if max_price is not None:
        stmt = stmt.where(Dish.price <= max_price)
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if min_spice is not None:
        stmt = stmt.where(Dish.spice_level >= min_spice)

    found = {}
    for r, dish in db.execute(stmt.order_by(Restaurant.rating.desc(), Dish.rating.desc())):
        if not is_open(r) or not is_safe(user, dish):
            continue
        travel = travel_minutes(user, r)
        if max_eta is not None and dish.prep_minutes + travel > max_eta:
            continue
        entry = found.setdefault(r.id, {**restaurant_view(r, travel), "dishes": []})
        if len(entry["dishes"]) < 3:
            entry["dishes"].append(dish_view(dish, travel))
    return list(found.values())[:limit]


def menu(db, user: User, restaurant_id: str) -> dict | None:
    r = db.get(Restaurant, restaurant_id)
    if not r or r.city != user.city:
        return None
    travel = travel_minutes(user, r)
    dishes = db.scalars(select(Dish).where(Dish.restaurant_id == r.id).order_by(Dish.id))
    return {**restaurant_view(r, travel),
            "dishes": [dish_view(d, travel) for d in dishes if is_safe(user, d)]}
