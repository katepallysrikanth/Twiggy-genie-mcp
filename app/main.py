import secrets
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from . import commerce, genie, orders
from .auth import create_token, current_user, passwords
from .db import SessionLocal
from .mcp_server import RequireToken, http_app, mcp
from .models import Restaurant, User



@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Commerce API", lifespan=lifespan)
app.router.routes.extend(http_app.routes)  # adds /mcp
app.add_middleware(RequireToken)
app.include_router(genie.router)

ALLERGENS = {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
ALIASES = {"peanuts": "peanut", "tree_nuts": "tree_nut", "eggs": "egg"}


class Profile(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] = []
    city: str
    budget: int = Field(500, gt=0)
    address: str = ""
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)

    @field_validator("allergens")
    @classmethod
    def known_allergens(cls, values):
        # An unknown spelling would never match a dish, so reject it
        cleaned = set()
        for value in values:
            name = value.strip().lower().replace(" ", "_")
            name = ALIASES.get(name, name)
            if name not in ALLERGENS:
                raise ValueError(f"Unknown allergen '{value}'. Use: {sorted(ALLERGENS)}")
            cleaned.add(name)
        return sorted(cleaned)


class Signup(Profile):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)


class Login(BaseModel):
    email: str
    password: str = Field(max_length=128)


def profile_fields(db, profile: Profile) -> dict:
    """Check the city and fill in a location if the user gave none."""
    data = profile.model_dump(include=set(Profile.model_fields))
    city, lat, lng = db.execute(
        select(Restaurant.city, func.avg(Restaurant.lat), func.avg(Restaurant.lng))
        .where(func.lower(Restaurant.city) == profile.city.strip().lower())
        .group_by(Restaurant.city)
    ).first() or (None, None, None)
    if not city:
        raise HTTPException(422, "We don't deliver in this city")
    data["city"] = city
    if data["lat"] is None or data["lng"] is None:
        data["lat"], data["lng"] = lat, lng  # middle of the city's restaurants
    return data


def create_user(profile: Profile, email: str, password: str) -> str:
    try:
        with SessionLocal.begin() as db:
            user = User(email=email, password_hash=passwords.hash(password),
                        **profile_fields(db, profile))
            db.add(user)
            db.flush()
            return create_token(user.id)
    except IntegrityError:
        raise HTTPException(409, "Email already registered")


@app.post("/api/signup")
def signup(body: Signup):
    return {"token": create_user(body, body.email.lower(), body.password)}


@app.post("/api/login")
def login(body: Login):
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == body.email.lower()))
    if not user or not passwords.verify(body.password, user.password_hash):
        raise HTTPException(401, "Wrong email or password")
    return {"token": create_token(user.id)}


@app.post("/api/eval/token")
def eval_token(profile: Profile):
    email = f"eval-{secrets.token_hex(8)}@twiggy.test"
    return {"token": create_user(profile, email, secrets.token_urlsafe(24))}


def public(user: User) -> dict:
    return {key: getattr(user, key) for key in
            ("email", "diet", "allergens", "city", "address", "lat", "lng", "budget")}


@app.get("/api/profile")
def get_profile(user: User = Depends(current_user)):
    return public(user)


@app.put("/api/profile")
def update_profile(body: Profile, user: User = Depends(current_user)):
    with SessionLocal.begin() as db:
        row = db.get(User, user.id)
        for key, value in profile_fields(db, body).items():
            setattr(row, key, value)
    return public(row)


@app.get("/api/restaurants")
def search_restaurants(query: str | None = None, cuisine: str | None = None,
                       veg_only: bool = False, max_price: int | None = None,
                       min_rating: float | None = None, min_spice: int | None = None,
                       max_eta: int | None = None, user: User = Depends(current_user)):
    with SessionLocal() as db:
        return commerce.search(db, user, query, cuisine, veg_only, max_price,
                               min_rating, min_spice, max_eta)


@app.get("/api/restaurants/{restaurant_id}/menu")
def get_menu(restaurant_id: str, user: User = Depends(current_user)):
    with SessionLocal() as db:
        result = commerce.menu(db, user, restaurant_id)
    if not result:
        raise HTTPException(404, "Restaurant not found in your city")
    return result


@app.exception_handler(orders.RuleError)
def rule_error(request: Request, error: orders.RuleError):
    return JSONResponse({"detail": str(error)}, status_code=409)


class CartChange(BaseModel):
    dish_id: str
    quantity: int = 1


class PlaceOrder(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False


def run(action, user, *args):
    """One database transaction: all changes save, or none do."""
    with SessionLocal.begin() as db:
        return action(db, user, *args)


@app.get("/api/cart")
def view_cart(user: User = Depends(current_user)):
    return run(orders.view_cart, user)


@app.post("/api/cart")
def add_to_cart(body: CartChange, user: User = Depends(current_user)):
    return run(orders.add_to_cart, user, body.dish_id, body.quantity)


@app.post("/api/orders/preview")
def preview_order(user: User = Depends(current_user)):
    return run(orders.preview_order, user)


@app.post("/api/orders")
def place_order(body: PlaceOrder, user: User = Depends(current_user)):
    return run(orders.place_order, user, body.confirmation_id, body.confirm_high_value)


@app.get("/api/orders/{order_id}")
def track_order(order_id: int, user: User = Depends(current_user)):
    return run(orders.track_order, user, order_id)


@app.post("/api/orders/{order_id}/cancel")
def cancel_order(order_id: int, user: User = Depends(current_user)):
    return run(orders.cancel_order, user, order_id)
