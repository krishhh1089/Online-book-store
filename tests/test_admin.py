"""Tests for admin authentication, book CRUD + cover upload, order statuses, and stock restoration."""

from io import BytesIO
from pathlib import Path
from PIL import Image
from sqlalchemy import select

from app.models import Book, Category, Order
from app.security import rate_limiter
from tests.conftest import ADMIN_TEST_PASSWORD, extract_csrf


def _admin_login(client, password: str = ADMIN_TEST_PASSWORD):
    login_page = client.get("/admin/login")
    csrf = extract_csrf(login_page.text)
    return client.post(
        "/admin/login",
        data={"username": "admin", "password": password, "csrf_token": csrf},
        follow_redirects=False,
    )


def test_admin_access_requires_authentication(client):
    for path in ("/admin", "/admin/books", "/admin/books/new", "/admin/orders"):
        res = client.get(path, follow_redirects=False)
        assert res.status_code == 303
        assert res.headers["location"] == "/admin/login"

    for post_path in ("/admin/books/new", "/admin/books/1/delete", "/admin/orders/1/status"):
        res = client.post(post_path, data={}, follow_redirects=False)
        assert res.status_code == 401


def test_admin_login_password_check_and_rate_limit(client):
    for _ in range(5):
        bad = _admin_login(client, password="wrong-password")
        assert bad.status_code == 401

    rate_limited = _admin_login(client, password=ADMIN_TEST_PASSWORD)
    assert rate_limited.status_code == 429

    rate_limiter.reset()
    ok = _admin_login(client, password=ADMIN_TEST_PASSWORD)
    assert ok.status_code == 303
    assert ok.headers["location"] == "/admin"


def test_admin_add_edit_delete_book_with_cover_upload(client, test_env):
    assert _admin_login(client).status_code == 303

    form_page = client.get("/admin/books/new")
    csrf = extract_csrf(form_page.text)

    with test_env["session_factory"]() as db:
        temples_cat_id = db.scalar(select(Category.id).where(Category.slug == "temples"))

    # Invalid file upload is rejected
    bad_upload = client.post(
        "/admin/books/new",
        data={
            "csrf_token": csrf,
            "title": "Bad Cover Test Book",
            "author": "Test Author",
            "temple": "Pashupatinath",
            "category_id": str(temples_cat_id),
            "language": "English",
            "description": "Testing that non-image uploads are rejected safely.",
            "price": "300.00",
            "stock": "5",
            "is_active": "1",
        },
        files={"cover_file": ("not_image.txt", BytesIO(b"hello world"), "text/plain")},
    )
    assert bad_upload.status_code == 400
    assert "not a valid JPG, PNG, or WEBP image" in bad_upload.text

    # Valid PNG upload succeeds
    png_buf = BytesIO()
    Image.new("RGB", (80, 100), color=(200, 90, 23)).save(png_buf, format="PNG")
    png_buf.seek(0)

    created = client.post(
        "/admin/books/new",
        data={
            "csrf_token": csrf,
            "title": "Guhyeshwari Temple Traditions",
            "author": "Pandit Narayan Bhatta",
            "temple": "Guhyeshwari Temple",
            "category_id": str(temples_cat_id),
            "language": "English",
            "description": "Sacred history and annual festivals of the Guhyeshwari Shakti Peetha.",
            "price": "425.00",
            "stock": "4",
            "is_featured": "1",
            "is_active": "1",
        },
        files={"cover_file": ("guhyeshwari.png", png_buf, "image/png")},
        follow_redirects=False,
    )
    assert created.status_code == 303

    with test_env["session_factory"]() as db:
        book = db.scalar(select(Book).where(Book.title == "Guhyeshwari Temple Traditions"))
        assert book is not None
        assert book.cover_image and book.cover_image.startswith("/static/uploads/")
        cover_file = test_env["upload_dir"] / Path(book.cover_image).name
        assert cover_file.is_file()
        book_id = book.id

    # Edit book price & stock
    edit_page = client.get(f"/admin/books/{book_id}/edit")
    csrf_edit = extract_csrf(edit_page.text)
    updated = client.post(
        f"/admin/books/{book_id}/edit",
        data={
            "csrf_token": csrf_edit,
            "title": "Guhyeshwari Temple Traditions (Revised)",
            "author": "Pandit Narayan Bhatta",
            "temple": "Guhyeshwari Temple",
            "category_id": str(temples_cat_id),
            "language": "English",
            "description": "Updated edition covering sacred architecture and festivals.",
            "price": "475.00",
            "stock": "9",
            "is_featured": "1",
            "is_active": "1",
        },
        follow_redirects=False,
    )
    assert updated.status_code == 303

    with test_env["session_factory"]() as db:
        book = db.scalar(select(Book).where(Book.id == book_id))
        assert str(book.price) == "475.00"
        assert book.stock == 9

    # Delete book & verify uploaded cover removed
    books_page = client.get("/admin/books")
    csrf_del = extract_csrf(books_page.text)
    deleted = client.post(
        f"/admin/books/{book_id}/delete",
        data={"csrf_token": csrf_del},
        follow_redirects=False,
    )
    assert deleted.status_code == 303
    assert not cover_file.exists()


def test_admin_order_status_and_stock_restoration_on_cancel(client, test_env):
    # Place an order for 4 copies of Pashupatinath book (initial stock 14)
    detail = client.get("/books/pashupatinath-sacred-stone-and-living-river")
    csrf = extract_csrf(detail.text)
    client.post(
        "/cart/add",
        data={"book_id": 1, "quantity": 4, "csrf_token": csrf, "next_url": "/checkout"},
    )
    co = client.get("/checkout")
    csrf_co = extract_csrf(co.text)
    client.post(
        "/checkout",
        data={
            "csrf_token": csrf_co,
            "customer_name": "Hari Bahadur",
            "phone": "9841000111",
            "address": "Patan Durbar Square, Lalitpur",
            "pin_code": "44700",
            "payment_method": "upi",
        },
    )

    with test_env["session_factory"]() as db:
        book = db.scalar(select(Book).where(Book.id == 1))
        assert book.stock == 10
        order = db.scalar(select(Order).order_by(Order.id.desc()))
        order_id = order.id

    assert _admin_login(client).status_code == 303

    # Verify dashboard shows low-stock books and sales summary
    dash = client.get("/admin")
    assert dash.status_code == 200
    assert "Muktinath: Shrine of Liberation in Mustang" in dash.text
    assert "2160.00" in dash.text

    # Confirm UPI payment -> paid
    ord_page = client.get(f"/admin/orders/{order_id}")
    csrf_ord = extract_csrf(ord_page.text)
    paid = client.post(
        f"/admin/orders/{order_id}/status",
        data={"csrf_token": csrf_ord, "status": "paid", "admin_notes": "UPI Ref 123456"},
        follow_redirects=True,
    )
    assert paid.status_code == 200
    assert "updated to &#39;paid&#39;" in paid.text or "updated to 'paid'" in paid.text

    # Cancel order -> stock restored once (10 -> 14)
    cancelled = client.post(
        f"/admin/orders/{order_id}/status",
        data={"csrf_token": csrf_ord, "status": "cancelled", "admin_notes": "Refunded"},
        follow_redirects=True,
    )
    assert cancelled.status_code == 200
    assert "Stock has been restored" in cancelled.text

    with test_env["session_factory"]() as db:
        book = db.scalar(select(Book).where(Book.id == 1))
        assert book.stock == 14

    # Attempting to cancel again does not double-restore, and reopening is blocked
    reopen = client.post(
        f"/admin/orders/{order_id}/status",
        data={"csrf_token": csrf_ord, "status": "paid"},
        follow_redirects=True,
    )
    assert "cannot be reopened" in reopen.text

    with test_env["session_factory"]() as db:
        book = db.scalar(select(Book).where(Book.id == 1))
        assert book.stock == 14
