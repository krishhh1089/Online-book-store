"""Shopping cart routes backed by signed session storage."""

from decimal import Decimal
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import Book
from app.security import add_flash, get_cart, verify_csrf_token
from app.templating import templates

router = APIRouter(tags=["cart"])


def _safe_redirect_target(next_url: str | None, fallback: str = "/cart") -> str:
    """Allow only local relative redirect paths to prevent open redirects."""
    if not next_url:
        return fallback
    candidate = next_url.strip()
    if candidate.startswith("/") and not candidate.startswith("//"):
        return candidate
    return fallback


def build_cart_summary(db: Session, cart: dict[str, int]) -> dict:
    """Resolve session cart IDs against live database books and stock."""
    if not cart:
        return {"items": [], "total_amount": Decimal("0.00"), "has_stock_issues": False}

    book_ids = [int(bid) for bid in cart.keys()]
    books = db.scalars(
        select(Book)
        .options(joinedload(Book.category))
        .where(Book.id.in_(book_ids))
    ).all()
    book_map = {b.id: b for b in books}

    items: list[dict] = []
    total_amount = Decimal("0.00")
    has_stock_issues = False

    for bid_str, qty in cart.items():
        book = book_map.get(int(bid_str))
        if book is None or not book.is_active:
            has_stock_issues = True
            items.append(
                {
                    "book_id": int(bid_str),
                    "book": None,
                    "quantity": qty,
                    "subtotal": Decimal("0.00"),
                    "stock_issue": "This book is no longer available. Please remove it.",
                }
            )
            continue

        stock_issue = None
        if book.stock <= 0:
            stock_issue = "Currently out of stock. Please remove it before checkout."
            has_stock_issues = True
        elif qty > book.stock:
            stock_issue = f"Only {book.stock} in stock. Please reduce quantity."
            has_stock_issues = True

        subtotal = Decimal(book.price) * qty
        total_amount += subtotal
        items.append(
            {
                "book_id": book.id,
                "book": book,
                "quantity": qty,
                "subtotal": subtotal,
                "stock_issue": stock_issue,
            }
        )

    return {
        "items": items,
        "total_amount": total_amount,
        "has_stock_issues": has_stock_issues,
    }


@router.get("/cart", response_class=HTMLResponse)
def view_cart(request: Request, db: Session = Depends(get_db)):
    """Render the shopping cart page."""
    cart = get_cart(request)
    summary = build_cart_summary(db, cart)
    return templates.TemplateResponse(
        request=request,
        name="cart.html",
        context={
            "active_nav": "cart",
            "cart_items": summary["items"],
            "total_amount": summary["total_amount"],
            "has_stock_issues": summary["has_stock_issues"],
        },
    )


@router.post("/cart/add")
def add_to_cart(
    request: Request,
    book_id: int = Form(...),
    quantity: int = Form(default=1),
    csrf_token: str = Form(default=""),
    next_url: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Add a book copy to the session cart with stock and CSRF checks."""
    if not verify_csrf_token(request, csrf_token):
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 403,
                "title": "Security Check Failed",
                "message": "Your form session expired or CSRF token was invalid. Please go back and try again.",
            },
            status_code=403,
        )

    book = db.scalar(select(Book).where(Book.id == book_id, Book.is_active.is_(True)))
    if book is None:
        add_flash(request, "Book not found or unavailable.", "danger")
        return RedirectResponse(url="/books", status_code=303)

    if quantity < 1 or quantity > 99:
        add_flash(request, "Quantity must be between 1 and 99.", "warning")
        return RedirectResponse(url=f"/books/{book.slug}", status_code=303)

    if book.stock <= 0:
        add_flash(request, f"'{book.title}' is currently out of stock.", "warning")
        return RedirectResponse(url=f"/books/{book.slug}", status_code=303)

    cart = get_cart(request)
    key = str(book.id)
    current_qty = cart.get(key, 0)
    desired_qty = current_qty + quantity

    if desired_qty > book.stock:
        add_flash(
            request,
            f"Only {book.stock} copies of '{book.title}' are in stock (you already have {current_qty} in cart).",
            "warning",
        )
        return RedirectResponse(url=f"/books/{book.slug}", status_code=303)

    cart[key] = desired_qty
    request.session["cart"] = cart
    add_flash(request, f"Added '{book.title}' to your cart.", "success")
    target = _safe_redirect_target(next_url, fallback=f"/books/{book.slug}")
    return RedirectResponse(url=target, status_code=303)


@router.post("/cart/update")
def update_cart_item(
    request: Request,
    book_id: int = Form(...),
    quantity: int = Form(...),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Update quantity of a book in the session cart."""
    if not verify_csrf_token(request, csrf_token):
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 403,
                "title": "Security Check Failed",
                "message": "Invalid or missing CSRF token. Please refresh the cart page and try again.",
            },
            status_code=403,
        )

    cart = get_cart(request)
    key = str(book_id)
    if key not in cart:
        return RedirectResponse(url="/cart", status_code=303)

    if quantity <= 0:
        cart.pop(key, None)
        request.session["cart"] = cart
        add_flash(request, "Item removed from cart.", "info")
        return RedirectResponse(url="/cart", status_code=303)

    if quantity > 99:
        add_flash(request, "Maximum 99 copies per book per order.", "warning")
        return RedirectResponse(url="/cart", status_code=303)

    book = db.scalar(select(Book).where(Book.id == book_id, Book.is_active.is_(True)))
    if book is None or book.stock <= 0:
        cart.pop(key, None)
        request.session["cart"] = cart
        add_flash(request, "Removed unavailable book from cart.", "warning")
        return RedirectResponse(url="/cart", status_code=303)

    if quantity > book.stock:
        cart[key] = book.stock
        request.session["cart"] = cart
        add_flash(
            request,
            f"Adjusted '{book.title}' quantity to available stock ({book.stock}).",
            "warning",
        )
        return RedirectResponse(url="/cart", status_code=303)

    cart[key] = quantity
    request.session["cart"] = cart
    add_flash(request, "Cart updated.", "success")
    return RedirectResponse(url="/cart", status_code=303)


@router.post("/cart/remove")
def remove_cart_item(
    request: Request,
    book_id: int = Form(...),
    csrf_token: str = Form(default=""),
):
    """Remove an item from the session cart."""
    if not verify_csrf_token(request, csrf_token):
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 403,
                "title": "Security Check Failed",
                "message": "Invalid or missing CSRF token. Please refresh the cart page and try again.",
            },
            status_code=403,
        )

    cart = get_cart(request)
    if str(book_id) in cart:
        cart.pop(str(book_id), None)
        request.session["cart"] = cart
        add_flash(request, "Book removed from cart.", "info")
    return RedirectResponse(url="/cart", status_code=303)
