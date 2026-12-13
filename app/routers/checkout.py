"""Checkout, order confirmation, and customer order-tracking routes."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.database import get_db
from app.models import Order, PAYMENT_METHODS
from app.routers.cart import build_cart_summary
from app.security import (
    add_flash,
    get_cart,
    get_client_ip,
    rate_limiter,
    validate_phone,
    validate_pin_code,
    verify_csrf_token,
)
from app.services.orders import (
    CheckoutPayload,
    EmptyCartError,
    InsufficientStockError,
    OrderError,
    place_order,
)
from app.templating import templates

router = APIRouter(tags=["checkout"])


def _render_checkout(
    request: Request,
    db: Session,
    form_data: dict[str, str],
    errors: list[str],
    status_code: int = 200,
) -> HTMLResponse:
    """Render the checkout page with current cart summary and validation state."""
    settings = get_settings()
    cart = get_cart(request)
    summary = build_cart_summary(db, cart)
    return templates.TemplateResponse(
        request=request,
        name="checkout.html",
        context={
            "active_nav": "cart",
            "cart_items": summary["items"],
            "total_amount": summary["total_amount"],
            "has_stock_issues": summary["has_stock_issues"],
            "form_data": form_data,
            "errors": errors,
            "upi_id": settings.upi_id,
            "upi_payee_name": settings.upi_payee_name,
        },
        status_code=status_code,
    )


@router.get("/checkout", response_class=HTMLResponse)
def checkout_page(request: Request, db: Session = Depends(get_db)):
    """Show the checkout form when cart has items."""
    cart = get_cart(request)
    if not cart:
        add_flash(request, "Your cart is empty. Add a book before checking out.", "info")
        return RedirectResponse(url="/cart", status_code=303)

    summary = build_cart_summary(db, cart)
    if summary["has_stock_issues"]:
        add_flash(request, "Please resolve stock issues in your cart before checkout.", "warning")
        return RedirectResponse(url="/cart", status_code=303)

    return _render_checkout(
        request=request,
        db=db,
        form_data={
            "customer_name": "",
            "phone": "",
            "address": "",
            "pin_code": "",
            "payment_method": "cod",
        },
        errors=[],
    )


@router.post("/checkout", response_class=HTMLResponse)
def submit_checkout(
    request: Request,
    customer_name: str = Form(default=""),
    phone: str = Form(default=""),
    address: str = Form(default=""),
    pin_code: str = Form(default=""),
    payment_method: str = Form(default="cod"),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Validate checkout input, enforce rate limits & CSRF, and place order atomically."""
    if not verify_csrf_token(request, csrf_token):
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 403,
                "title": "Security Check Failed",
                "message": "Your session or CSRF token was invalid. Please reload checkout and try again.",
            },
            status_code=403,
        )

    client_ip = get_client_ip(request)
    allowed, retry_after = rate_limiter.check_and_record(
        scope="checkout",
        key=client_ip,
        limit=10,
        window_seconds=300,
    )
    if not allowed:
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 429,
                "title": "Too Many Order Attempts",
                "message": f"Please wait {retry_after} seconds before placing another order.",
            },
            status_code=429,
        )

    cart = get_cart(request)
    if not cart:
        add_flash(request, "Your cart is empty.", "warning")
        return RedirectResponse(url="/cart", status_code=303)

    cleaned_name = customer_name.strip()
    cleaned_address = address.strip()
    cleaned_method = payment_method.strip().lower()

    errors: list[str] = []
    if len(cleaned_name) < 2 or len(cleaned_name) > 150:
        errors.append("Please enter your full name (2 to 150 characters).")

    normalized_phone, phone_err = validate_phone(phone)
    if phone_err:
        errors.append(phone_err)

    if len(cleaned_address) < 10 or len(cleaned_address) > 500:
        errors.append("Please enter a complete delivery address (at least 10 characters).")

    cleaned_pin, pin_err = validate_pin_code(pin_code)
    if pin_err:
        errors.append(pin_err)

    if cleaned_method not in PAYMENT_METHODS:
        errors.append("Please choose Cash on Delivery or UPI.")

    form_data = {
        "customer_name": cleaned_name,
        "phone": phone.strip(),
        "address": cleaned_address,
        "pin_code": pin_code.strip(),
        "payment_method": cleaned_method if cleaned_method in PAYMENT_METHODS else "cod",
    }

    if errors:
        return _render_checkout(request, db, form_data, errors, status_code=400)

    cart_int = {int(k): v for k, v in cart.items()}
    payload = CheckoutPayload(
        customer_name=cleaned_name,
        phone=normalized_phone,
        address=cleaned_address,
        pin_code=cleaned_pin,
        payment_method=cleaned_method,
    )

    try:
        order = place_order(db, cart_int, payload)
    except EmptyCartError:
        add_flash(request, "Your cart is empty.", "warning")
        return RedirectResponse(url="/cart", status_code=303)
    except InsufficientStockError as exc:
        return _render_checkout(request, db, form_data, [str(exc)], status_code=409)
    except OrderError as exc:
        return _render_checkout(request, db, form_data, [str(exc)], status_code=400)

    request.session["cart"] = {}
    request.session["last_order_number"] = order.order_number
    request.session["customer_profile"] = {
        "name": order.customer_name,
        "phone": order.phone,
    }
    return RedirectResponse(
        url=f"/checkout/confirmation/{order.order_number}",
        status_code=303,
    )


@router.get("/checkout/confirmation/{order_number}", response_class=HTMLResponse)
def order_confirmation(order_number: str, request: Request, db: Session = Depends(get_db)):
    """Show confirmation page for the order just placed in this session."""
    if request.session.get("last_order_number") != order_number:
        add_flash(
            request,
            "Please enter your order number and phone number to view order details.",
            "info",
        )
        return RedirectResponse(url="/track", status_code=303)

    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.order_number == order_number)
    )
    if order is None:
        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"message": "Order not found."},
            status_code=404,
        )

    settings = get_settings()
    return templates.TemplateResponse(
        request=request,
        name="order_confirmation.html",
        context={
            "active_nav": "track",
            "order": order,
            "upi_id": settings.upi_id,
            "upi_payee_name": settings.upi_payee_name,
        },
    )


@router.get("/track", response_class=HTMLResponse)
def track_order_form(request: Request):
    """Render the customer order-tracking lookup form."""
    return templates.TemplateResponse(
        request=request,
        name="track_order.html",
        context={
            "active_nav": "track",
            "order": None,
            "error": None,
            "order_number_input": "",
            "phone_input": "",
        },
    )


@router.post("/track", response_class=HTMLResponse)
def track_order_lookup(
    request: Request,
    order_number: str = Form(default=""),
    phone: str = Form(default=""),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Look up an order using both order number and phone number."""
    if not verify_csrf_token(request, csrf_token):
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 403,
                "title": "Security Check Failed",
                "message": "Invalid or missing CSRF token. Please reload the page and try again.",
            },
            status_code=403,
        )

    client_ip = get_client_ip(request)
    allowed, retry_after = rate_limiter.check_and_record(
        scope="track",
        key=client_ip,
        limit=20,
        window_seconds=300,
    )
    if not allowed:
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 429,
                "title": "Too Many Lookup Attempts",
                "message": f"Please wait {retry_after} seconds before checking another order.",
            },
            status_code=429,
        )

    cleaned_order_no = order_number.strip().upper()
    normalized_phone, phone_err = validate_phone(phone)

    if not cleaned_order_no or phone_err:
        return templates.TemplateResponse(
            request=request,
            name="track_order.html",
            context={
                "active_nav": "track",
                "order": None,
                "error": "Please enter a valid order number and phone number.",
                "order_number_input": order_number.strip(),
                "phone_input": phone.strip(),
            },
            status_code=400,
        )

    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(
            func.upper(Order.order_number) == cleaned_order_no,
            Order.phone == normalized_phone,
        )
    )

    if order is None:
        return templates.TemplateResponse(
            request=request,
            name="track_order.html",
            context={
                "active_nav": "track",
                "order": None,
                "error": "No matching order was found for that order number and phone number.",
                "order_number_input": cleaned_order_no,
                "phone_input": phone.strip(),
            },
            status_code=404,
        )

    settings = get_settings()
    return templates.TemplateResponse(
        request=request,
        name="track_order.html",
        context={
            "active_nav": "track",
            "order": order,
            "error": None,
            "order_number_input": cleaned_order_no,
            "phone_input": phone.strip(),
            "upi_id": settings.upi_id,
            "upi_payee_name": settings.upi_payee_name,
        },
    )
