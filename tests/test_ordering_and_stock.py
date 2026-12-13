"""Tests for cart, checkout, CSRF, rate limiting, order tracking, and concurrency-safe stock."""

from concurrent.futures import ThreadPoolExecutor
import re
from threading import Barrier
from sqlalchemy import select

from app.models import Book, Order, OrderItem
from app.services.orders import CheckoutPayload, InsufficientStockError, place_order
from tests.conftest import extract_csrf


def test_cart_add_update_remove_and_stock_cap(client, test_env):
    with test_env["session_factory"]() as db:
        book = db.scalar(
            select(Book).where(Book.slug == "devi-bhagavatam-guhyeshwari-shakti-peethas")
        )
        assert book.stock == 2
        book_id = book.id

    detail = client.get(f"/books/{book.slug}")
    csrf = extract_csrf(detail.text)

    # Attempting to add more than stock is rejected with a warning
    over = client.post(
        "/cart/add",
        data={"book_id": book_id, "quantity": 5, "csrf_token": csrf, "next_url": "/cart"},
        follow_redirects=True,
    )
    assert over.status_code == 200
    assert "Only 2 copies" in over.text

    # Add 1 copy, then update to 2, then remove
    client.post(
        "/cart/add",
        data={"book_id": book_id, "quantity": 1, "csrf_token": csrf, "next_url": "/cart"},
    )
    cart_page = client.get("/cart")
    csrf_cart = extract_csrf(cart_page.text)
    updated = client.post(
        "/cart/update",
        data={"book_id": book_id, "quantity": 2, "csrf_token": csrf_cart},
        follow_redirects=True,
    )
    assert "960.00" in updated.text

    removed = client.post(
        "/cart/remove",
        data={"book_id": book_id, "csrf_token": csrf_cart},
        follow_redirects=True,
    )
    assert "Your cart is currently empty" in removed.text


def test_checkout_requires_valid_csrf_and_validates_inputs(client):
    detail = client.get("/books/pashupatinath-sacred-stone-and-living-river")
    csrf = extract_csrf(detail.text)

    bad_csrf = client.post("/cart/add", data={"book_id": 1, "quantity": 1, "csrf_token": "invalid"})
    assert bad_csrf.status_code == 403

    client.post(
        "/cart/add",
        data={"book_id": 1, "quantity": 1, "csrf_token": csrf, "next_url": "/checkout"},
    )
    co = client.get("/checkout")
    csrf_co = extract_csrf(co.text)

    invalid_form = client.post(
        "/checkout",
        data={
            "csrf_token": csrf_co,
            "customer_name": "A",
            "phone": "123",
            "address": "short",
            "pin_code": "abc",
            "payment_method": "upi",
        },
    )
    assert invalid_form.status_code == 400
    assert "Please fix the following" in invalid_form.text


def test_checkout_upi_decrements_stock_and_allows_order_tracking(client, test_env):
    with test_env["session_factory"]() as db:
        book = db.scalar(
            select(Book).where(Book.slug == "pashupatinath-sacred-stone-and-living-river")
        )
        initial_stock = book.stock
        book_id = book.id

    detail = client.get("/books/pashupatinath-sacred-stone-and-living-river")
    csrf = extract_csrf(detail.text)
    client.post(
        "/cart/add",
        data={"book_id": book_id, "quantity": 3, "csrf_token": csrf, "next_url": "/checkout"},
    )

    co = client.get("/checkout")
    csrf_co = extract_csrf(co.text)
    confirm = client.post(
        "/checkout",
        data={
            "csrf_token": csrf_co,
            "customer_name": "Bishnu Sharma",
            "phone": "+91 98111-22233",
            "address": "14 Temple Road, Rishikesh, Uttarakhand",
            "pin_code": "249201",
            "payment_method": "upi",
        },
        follow_redirects=True,
    )
    assert confirm.status_code == 200
    match = re.search(r"(HTB-\d{8}-[A-Z0-9]+)", confirm.text)
    assert match is not None
    order_number = match.group(1)
    assert "UPI Payment Instructions" in confirm.text

    with test_env["session_factory"]() as db:
        refreshed_book = db.scalar(select(Book).where(Book.id == book_id))
        assert refreshed_book.stock == initial_stock - 3

    track_page = client.get("/track")
    csrf_track = extract_csrf(track_page.text)

    found = client.post(
        "/track",
        data={
            "csrf_token": csrf_track,
            "order_number": order_number.lower(),
            "phone": "+919811122233",
        },
    )
    assert found.status_code == 200
    assert "Bishnu Sharma" in found.text
    assert "Placed" in found.text

    wrong_phone = client.post(
        "/track",
        data={
            "csrf_token": csrf_track,
            "order_number": order_number,
            "phone": "9999999999",
        },
    )
    assert wrong_phone.status_code == 404


def test_checkout_rate_limiting(client):
    detail = client.get("/books/pashupatinath-sacred-stone-and-living-river")
    csrf = extract_csrf(detail.text)
    client.post(
        "/cart/add",
        data={"book_id": 1, "quantity": 1, "csrf_token": csrf, "next_url": "/checkout"},
    )
    co = client.get("/checkout")
    csrf_co = extract_csrf(co.text)

    # First 10 checkout attempts hit validation (400), 11th triggers 429 rate limit
    for _ in range(10):
        r = client.post(
            "/checkout",
            data={
                "csrf_token": csrf_co,
                "customer_name": "R",
                "phone": "bad",
                "address": "bad",
                "pin_code": "0",
                "payment_method": "cod",
            },
        )
        assert r.status_code == 400

    limited = client.post(
        "/checkout",
        data={
            "csrf_token": csrf_co,
            "customer_name": "R",
            "phone": "bad",
            "address": "bad",
            "pin_code": "0",
            "payment_method": "cod",
        },
    )
    assert limited.status_code == 429


def test_concurrent_orders_never_oversell_last_copy(test_env):
    """Simulate simultaneous checkout threads racing for limited stock."""
    SessionFactory = test_env["session_factory"]
    with SessionFactory() as db:
        book = db.scalar(
            select(Book).where(Book.slug == "devi-bhagavatam-guhyeshwari-shakti-peethas")
        )
        book.stock = 2
        db.commit()
        book_id = book.id

    num_buyers = 6
    barrier = Barrier(num_buyers)

    def attempt_buy(idx: int) -> str:
        barrier.wait()
        with SessionFactory() as db:
            try:
                order = place_order(
                    db,
                    {book_id: 1},
                    CheckoutPayload(
                        customer_name=f"Pilgrim {idx}",
                        phone=f"980000000{idx}",
                        address="108 Sacred Ghat Road, Kathmandu",
                        pin_code="44600",
                        payment_method="cod",
                    ),
                )
                return f"ok:{order.order_number}"
            except InsufficientStockError:
                return "out_of_stock"

    with ThreadPoolExecutor(max_workers=num_buyers) as pool:
        results = list(pool.map(attempt_buy, range(num_buyers)))

    successes = [r for r in results if r.startswith("ok:")]
    failures = [r for r in results if r == "out_of_stock"]

    assert len(successes) == 2
    assert len(failures) == 4

    with SessionFactory() as db:
        final_book = db.scalar(select(Book).where(Book.id == book_id))
        assert final_book.stock == 0
        ordered_items = db.scalars(
            select(OrderItem).where(OrderItem.book_id == book_id)
        ).all()
        assert sum(item.quantity for item in ordered_items) == 2
        assert len(db.scalars(select(Order)).all()) == 2
