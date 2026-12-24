"""Cart and order rules. The REST API and the MCP server both call these."""
import os
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update

from .commerce import is_open, is_safe
from .models import CartItem, Confirmation, Dish, Order, Restaurant, User

HIGH_VALUE = 2000
CONFIRM_MINUTES = 5
STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


class RuleError(Exception):
    """A business rule said no. The message is safe to show the user."""


def utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def cart_rows(db, user):
    return db.execute(
        select(CartItem, Dish).join(Dish, Dish.id == CartItem.dish_id)
        .where(CartItem.user_id == user.id).order_by(Dish.id)).all()


def view_cart(db, user: User) -> dict:
    rows = cart_rows(db, user)
    items = [{"dish_id": d.id, "name": d.name,
              "restaurant_name": db.get(Restaurant, d.restaurant_id).name,
              "price": d.price, "quantity": c.quantity,
              "line_total": d.price * c.quantity} for c, d in rows]
    total = sum(i["line_total"] for i in items)
    return {"restaurant_id": rows[0][1].restaurant_id if rows else None,
            "items": items, "total": total, "over_budget": total > user.budget,
            "needs_extra_confirmation": total > HIGH_VALUE}


def check_orderable(db, user, dish):
    restaurant = db.get(Restaurant, dish.restaurant_id) if dish else None
    if not restaurant or restaurant.city != user.city:
        raise RuleError("Dish not found in your city")
    if not is_safe(user, dish):
        raise RuleError("This dish conflicts with your diet or allergens")
    if not is_open(restaurant):
        raise RuleError("This restaurant is closed")


def add_to_cart(db, user: User, dish_id: str, quantity: int = 1) -> dict:
    """quantity is added to the cart. A negative number removes."""
    if quantity == 0 or abs(quantity) > 50:
        raise RuleError("Quantity must be between -50 and 50, and not 0")
    item = db.get(CartItem, (user.id, dish_id))
    new_quantity = (item.quantity if item else 0) + quantity
    if new_quantity <= 0:
        if item:
            db.delete(item)
    else:
        if quantity > 0:
            dish = db.get(Dish, dish_id)
            check_orderable(db, user, dish)
            if any(d.restaurant_id != dish.restaurant_id for _, d in cart_rows(db, user)):
                raise RuleError("Your cart has another restaurant's food. Remove it first")
        if new_quantity > 50:
            raise RuleError("Maximum 50 of one dish")
        if item:
            item.quantity = new_quantity
        else:
            db.add(CartItem(user_id=user.id, dish_id=dish_id, quantity=new_quantity))
    db.flush()
    return view_cart(db, user)


def checked_cart(db, user):
    rows = cart_rows(db, user)
    if not rows:
        raise RuleError("Your cart is empty")
    for _, dish in rows:  # profile or opening hours may have changed
        check_orderable(db, user, dish)
    return view_cart(db, user)


def preview_order(db, user: User) -> dict:
    cart = checked_cart(db, user)
    confirmation = Confirmation(
        id=secrets.token_urlsafe(24), user_id=user.id, cart_snapshot=cart["items"],
        total=cart["total"],
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=CONFIRM_MINUTES))
    db.add(confirmation)
    return {**cart, "confirmation_id": confirmation.id,
            "expires_at": confirmation.expires_at.isoformat(), "address": user.address}


def place_order(db, user: User, confirmation_id: str, confirm_high_value=False) -> dict:
    conf = db.get(Confirmation, confirmation_id)
    if not conf or conf.user_id != user.id:
        raise RuleError("Invalid confirmation id. Call preview_order first")
    if conf.used or utc(conf.expires_at) < datetime.now(timezone.utc):
        raise RuleError("Confirmation id already used or expired. Preview again")
    cart = checked_cart(db, user)
    if cart["items"] != conf.cart_snapshot:
        raise RuleError("Cart or price changed since the preview. Preview again")
    if conf.total > HIGH_VALUE and not confirm_high_value:
        raise RuleError(f"Total is above Rs {HIGH_VALUE}. Ask the user to confirm again")
    # Only one request can flip used, so one preview cannot create two orders
    claimed = db.execute(update(Confirmation).where(
        Confirmation.id == conf.id, Confirmation.used.is_(False)).values(used=True))
    if claimed.rowcount != 1:
        raise RuleError("Confirmation id already used")
    order = Order(user_id=user.id, restaurant_id=cart["restaurant_id"],
                  items=cart["items"], total=cart["total"])
    db.add(order)
    db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    db.flush()
    return order_view(order)


def own_order(db, user, order_id):
    order = db.get(Order, order_id, with_for_update=True)
    if not order or order.user_id != user.id:
        raise RuleError("Order not found")
    # Simulator: move one step forward for every ORDER_STEP_SECONDS passed
    if order.status != "CANCELLED":
        step = int(os.getenv("ORDER_STEP_SECONDS", "60"))
        passed = (datetime.now(timezone.utc) - utc(order.created_at)).total_seconds()
        order.status = STATUSES[min(int(passed // step), len(STATUSES) - 1)]
    return order


def order_view(order: Order) -> dict:
    return {"order_id": order.id, "status": order.status, "items": order.items,
            "total": order.total, "restaurant_id": order.restaurant_id}


def track_order(db, user: User, order_id: int) -> dict:
    return order_view(own_order(db, user, order_id))


def cancel_order(db, user: User, order_id: int) -> dict:
    order = own_order(db, user, order_id)
    if order.status not in ("PLACED", "ACCEPTED"):
        raise RuleError(f"Cannot cancel an order that is {order.status}")
    order.status = "CANCELLED"
    return order_view(order)
