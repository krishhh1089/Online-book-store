"""Order placement service with atomic, concurrency-safe stock reservation."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import secrets
from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models import Book, Order, OrderItem, PAYMENT_METHODS


class OrderError(Exception):
    """Base domain error for order processing."""


class EmptyCartError(OrderError):
    """Raised when attempting to place an order with no items."""


class InsufficientStockError(OrderError):
    """Raised when requested quantity exceeds available stock during atomic reservation."""


def generate_order_number() -> str:
    """Generate a readable, collision-resistant order number."""
    date_part = datetime.now(timezone.utc).strftime("%Y%m%d")
    random_part = secrets.token_hex(3).upper()
    return f"HTB-{date_part}-{random_part}"


@dataclass(frozen=True)
class CheckoutPayload:
    customer_name: str
    phone: str
    address: str
    pin_code: str
    payment_method: str


def place_order(
    db: Session,
    cart_items: dict[int, int],
    payload: CheckoutPayload,
) -> Order:
    """Atomically reserve stock and create an Order + OrderItems.

    Uses a deterministic book_id lock order and an atomic conditional UPDATE
    (`WHERE id = :id AND is_active = true AND stock >= :qty`) so concurrent
    checkouts can never oversell stock on either PostgreSQL or SQLite.
    """
    normalized_items = {
        int(book_id): int(qty)
        for book_id, qty in cart_items.items()
        if int(book_id) > 0 and int(qty) > 0
    }
    if not normalized_items:
        raise EmptyCartError("Your cart is empty.")

    if payload.payment_method not in PAYMENT_METHODS:
        raise OrderError("Unsupported payment method selected.")

    # Sort book IDs so concurrent multi-book orders acquire locks in the same order.
    ordered_ids = sorted(normalized_items.keys())

    # Retry briefly on transient SQLite lock contention.
    max_attempts = 3 if db.bind and db.bind.dialect.name == "sqlite" else 1

    for attempt in range(max_attempts):
        try:
            return _execute_order_transaction(db, ordered_ids, normalized_items, payload)
        except OperationalError:
            db.rollback()
            if attempt == max_attempts - 1:
                raise
    raise OrderError("Unable to complete order due to concurrent database contention.")


def _execute_order_transaction(
    db: Session,
    ordered_ids: list[int],
    normalized_items: dict[int, int],
    payload: CheckoutPayload,
) -> Order:
    """Execute the stock-decrement and order-creation transaction."""
    is_sqlite = bool(db.bind and db.bind.dialect.name == "sqlite")
    if is_sqlite and not db.in_transaction():
        db.execute(text("BEGIN IMMEDIATE"))

    books = db.scalars(
        select(Book).where(Book.id.in_(ordered_ids)).order_by(Book.id.asc())
    ).all()
    book_map = {b.id: b for b in books}

    for book_id in ordered_ids:
        book = book_map.get(book_id)
        if book is None or not book.is_active:
            db.rollback()
            raise InsufficientStockError(
                "One of the books in your cart is no longer available."
            )

    order_items_to_create: list[OrderItem] = []
    total_amount = Decimal("0.00")

    for book_id in ordered_ids:
        qty = normalized_items[book_id]
        book = book_map[book_id]

        # Atomic conditional decrement prevents overselling under race conditions.
        res = db.execute(
            update(Book)
            .where(
                Book.id == book_id,
                Book.is_active.is_(True),
                Book.stock >= qty,
            )
            .values(stock=Book.stock - qty)
        )
        if res.rowcount != 1:
            db.rollback()
            latest = db.scalar(select(Book).where(Book.id == book_id))
            avail = latest.stock if latest and latest.is_active else 0
            raise InsufficientStockError(
                f"Not enough stock for '{book.title}'. Available right now: {avail}."
            )

        line_price = Decimal(book.price)
        total_amount += line_price * qty
        order_items_to_create.append(
            OrderItem(
                book_id=book.id,
                book_title=book.title,
                quantity=qty,
                unit_price=line_price,
            )
        )

    order = Order(
        order_number=generate_order_number(),
        customer_name=payload.customer_name,
        phone=payload.phone,
        address=payload.address,
        pin_code=payload.pin_code,
        payment_method=payload.payment_method,
        status="placed",
        total_amount=total_amount,
        stock_restored=False,
        items=order_items_to_create,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order
