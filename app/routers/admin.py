"""Admin dashboard, authentication, book management, and order management routes."""

from decimal import Decimal, InvalidOperation
import secrets
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.config import get_settings
from app.database import get_db
from app.models import Book, Category, ORDER_STATUSES, Order
from app.security import add_flash, get_client_ip, rate_limiter, verify_csrf_token
from app.services.admin import (
    AdminServiceError,
    delete_uploaded_cover,
    generate_unique_slug,
    get_sales_summary,
    is_admin_authenticated,
    save_cover_image,
    update_order_status,
    verify_admin_credentials,
)
from app.templating import templates

router = APIRouter(prefix="/admin", tags=["admin"])


def _unauthorized_post_response(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="error.html",
        context={
            "status_code": 401,
            "title": "Admin Authentication Required",
            "message": "Please sign in as an administrator to perform this action.",
        },
        status_code=401,
    )


def _bad_csrf_response(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="error.html",
        context={
            "status_code": 403,
            "title": "Security Check Failed",
            "message": "Invalid or missing CSRF token. Please reload the form and try again.",
        },
        status_code=403,
    )


def _validate_book_form(
    db: Session,
    title: str,
    author: str,
    temple: str,
    category_id: str,
    language: str,
    description: str,
    price: str,
    stock: str,
) -> tuple[dict | None, list[str]]:
    """Validate book creation/editing form inputs."""
    errors: list[str] = []

    clean_title = title.strip()
    clean_author = author.strip()
    clean_temple = temple.strip()
    clean_language = language.strip()
    clean_description = description.strip()

    if len(clean_title) < 2 or len(clean_title) > 255:
        errors.append("Title must be between 2 and 255 characters.")
    if len(clean_author) < 2 or len(clean_author) > 200:
        errors.append("Author must be between 2 and 200 characters.")
    if len(clean_temple) > 200:
        errors.append("Temple name must be 200 characters or fewer.")
    if len(clean_language) < 2 or len(clean_language) > 80:
        errors.append("Language must be between 2 and 80 characters.")
    if len(clean_description) < 10:
        errors.append("Description must be at least 10 characters.")

    parsed_cat_id = 0
    try:
        parsed_cat_id = int(category_id)
    except ValueError:
        errors.append("Please select a valid category.")

    if parsed_cat_id and db.scalar(select(Category.id).where(Category.id == parsed_cat_id)) is None:
        errors.append("Selected category does not exist.")

    parsed_price = Decimal("0.00")
    try:
        parsed_price = Decimal(price.strip())
        if not parsed_price.is_finite() or parsed_price < 0:
            errors.append("Price must be zero or greater.")
    except InvalidOperation:
        errors.append("Price must be a valid decimal amount.")

    parsed_stock = 0
    try:
        parsed_stock = int(stock.strip())
        if parsed_stock < 0:
            errors.append("Stock cannot be negative.")
    except ValueError:
        errors.append("Stock must be a whole number.")

    if errors:
        return None, errors

    return {
        "title": clean_title,
        "author": clean_author,
        "temple": clean_temple,
        "category_id": parsed_cat_id,
        "language": clean_language,
        "description": clean_description,
        "price": parsed_price.quantize(Decimal("0.01")),
        "stock": parsed_stock,
    }, []


@router.get("/login", response_class=HTMLResponse)
def admin_login_page(request: Request):
    """Render admin login form."""
    if is_admin_authenticated(request):
        return RedirectResponse(url="/admin", status_code=303)
    settings = get_settings()
    return templates.TemplateResponse(
        request=request,
        name="admin/login.html",
        context={
            "active_nav": "admin",
            "error": None,
            "username_input": "",
            "password_configured": bool(settings.admin_password_hash),
        },
    )


@router.post("/login", response_class=HTMLResponse)
def admin_login_submit(
    request: Request,
    username: str = Form(default=""),
    password: str = Form(default=""),
    csrf_token: str = Form(default=""),
):
    """Authenticate admin against hashed env password with CSRF & rate limiting."""
    if not verify_csrf_token(request, csrf_token):
        return _bad_csrf_response(request)

    client_ip = get_client_ip(request)
    allowed, retry_after = rate_limiter.check_and_record(
        scope="admin_login",
        key=client_ip,
        limit=5,
        window_seconds=300,
    )
    if not allowed:
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 429,
                "title": "Too Many Login Attempts",
                "message": f"Too many login attempts. Please wait {retry_after} seconds before trying again.",
            },
            status_code=429,
        )

    settings = get_settings()
    if not settings.admin_password_hash:
        return templates.TemplateResponse(
            request=request,
            name="admin/login.html",
            context={
                "active_nav": "admin",
                "error": "Admin password is not configured. Set ADMIN_PASSWORD_HASH in your environment.",
                "username_input": username.strip(),
                "password_configured": False,
            },
            status_code=503,
        )

    if not verify_admin_credentials(username, password):
        return templates.TemplateResponse(
            request=request,
            name="admin/login.html",
            context={
                "active_nav": "admin",
                "error": "Invalid username or password.",
                "username_input": username.strip(),
                "password_configured": True,
            },
            status_code=401,
        )

    # Rotate CSRF token and record admin session
    request.session["admin_user"] = settings.admin_username
    request.session["csrf_token"] = secrets.token_urlsafe(32)
    add_flash(request, "Signed in to the admin dashboard.", "success")
    return RedirectResponse(url="/admin", status_code=303)


@router.post("/logout")
def admin_logout(request: Request, csrf_token: str = Form(default="")):
    """Sign out of the admin session."""
    if not verify_csrf_token(request, csrf_token):
        return _bad_csrf_response(request)
    request.session.pop("admin_user", None)
    request.session["csrf_token"] = secrets.token_urlsafe(32)
    add_flash(request, "You have been signed out.", "info")
    return RedirectResponse(url="/admin/login", status_code=303)


@router.get("", response_class=HTMLResponse)
def admin_dashboard(request: Request, db: Session = Depends(get_db)):
    """Render admin overview with sales summary, low-stock books, and recent orders."""
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=303)

    settings = get_settings()
    summary = get_sales_summary(db)

    low_stock_books = db.scalars(
        select(Book)
        .options(joinedload(Book.category))
        .where(Book.is_active.is_(True), Book.stock <= settings.low_stock_threshold)
        .order_by(Book.stock.asc(), Book.title.asc())
    ).all()

    recent_orders = db.scalars(
        select(Order)
        .options(selectinload(Order.items))
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(8)
    ).all()

    return templates.TemplateResponse(
        request=request,
        name="admin/dashboard.html",
        context={
            "active_nav": "admin",
            "admin_tab": "dashboard",
            "summary": summary,
            "low_stock_books": low_stock_books,
            "recent_orders": recent_orders,
        },
    )


@router.get("/books", response_class=HTMLResponse)
def admin_books_list(request: Request, db: Session = Depends(get_db)):
    """List all books for admin management."""
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=303)

    books = db.scalars(
        select(Book)
        .options(joinedload(Book.category))
        .order_by(Book.is_active.desc(), Book.stock.asc(), Book.title.asc())
    ).all()

    return templates.TemplateResponse(
        request=request,
        name="admin/books.html",
        context={
            "active_nav": "admin",
            "admin_tab": "books",
            "books": books,
        },
    )


@router.get("/books/new", response_class=HTMLResponse)
def admin_new_book_form(request: Request, db: Session = Depends(get_db)):
    """Render form to create a new book."""
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=303)

    categories = db.scalars(select(Category).order_by(Category.display_order)).all()
    return templates.TemplateResponse(
        request=request,
        name="admin/book_form.html",
        context={
            "active_nav": "admin",
            "admin_tab": "books",
            "book": None,
            "categories": categories,
            "errors": [],
            "form_data": {
                "title": "",
                "author": "",
                "temple": "",
                "category_id": str(categories[0].id) if categories else "",
                "language": "English",
                "description": "",
                "price": "",
                "stock": "10",
                "is_featured": False,
                "is_active": True,
                "is_sample": False,
            },
        },
    )


@router.post("/books/new", response_class=HTMLResponse)
def admin_create_book(
    request: Request,
    title: str = Form(default=""),
    author: str = Form(default=""),
    temple: str = Form(default=""),
    category_id: str = Form(default=""),
    language: str = Form(default=""),
    description: str = Form(default=""),
    price: str = Form(default=""),
    stock: str = Form(default="0"),
    is_featured: str | None = Form(default=None),
    is_active: str | None = Form(default=None),
    is_sample: str | None = Form(default=None),
    cover_file: UploadFile | None = File(default=None),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Create a new book and optionally save an uploaded cover image."""
    if not is_admin_authenticated(request):
        return _unauthorized_post_response(request)
    if not verify_csrf_token(request, csrf_token):
        return _bad_csrf_response(request)

    categories = db.scalars(select(Category).order_by(Category.display_order)).all()
    cleaned, errors = _validate_book_form(
        db, title, author, temple, category_id, language, description, price, stock
    )

    cover_path: str | None = None
    if not errors and cover_file is not None and cover_file.filename:
        try:
            cover_path = save_cover_image(cover_file)
        except AdminServiceError as exc:
            errors.append(str(exc))

    if errors or cleaned is None:
        return templates.TemplateResponse(
            request=request,
            name="admin/book_form.html",
            context={
                "active_nav": "admin",
                "admin_tab": "books",
                "book": None,
                "categories": categories,
                "errors": errors,
                "form_data": {
                    "title": title.strip(),
                    "author": author.strip(),
                    "temple": temple.strip(),
                    "category_id": category_id,
                    "language": language.strip(),
                    "description": description.strip(),
                    "price": price.strip(),
                    "stock": stock.strip(),
                    "is_featured": bool(is_featured),
                    "is_active": bool(is_active),
                    "is_sample": bool(is_sample),
                },
            },
            status_code=400,
        )

    book = Book(
        title=cleaned["title"],
        slug=generate_unique_slug(db, cleaned["title"]),
        author=cleaned["author"],
        temple=cleaned["temple"],
        category_id=cleaned["category_id"],
        language=cleaned["language"],
        description=cleaned["description"],
        price=cleaned["price"],
        stock=cleaned["stock"],
        cover_image=cover_path,
        is_featured=bool(is_featured),
        is_active=bool(is_active),
        is_sample=bool(is_sample),
    )
    db.add(book)
    db.commit()
    add_flash(request, f"Added '{book.title}' to the catalogue.", "success")
    return RedirectResponse(url="/admin/books", status_code=303)


@router.get("/books/{book_id}/edit", response_class=HTMLResponse)
def admin_edit_book_form(book_id: int, request: Request, db: Session = Depends(get_db)):
    """Render form to edit an existing book."""
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=303)

    book = db.scalar(select(Book).where(Book.id == book_id))
    if book is None:
        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"message": "Book not found."},
            status_code=404,
        )

    categories = db.scalars(select(Category).order_by(Category.display_order)).all()
    return templates.TemplateResponse(
        request=request,
        name="admin/book_form.html",
        context={
            "active_nav": "admin",
            "admin_tab": "books",
            "book": book,
            "categories": categories,
            "errors": [],
            "form_data": {
                "title": book.title,
                "author": book.author,
                "temple": book.temple,
                "category_id": str(book.category_id),
                "language": book.language,
                "description": book.description,
                "price": f"{book.price:.2f}",
                "stock": str(book.stock),
                "is_featured": book.is_featured,
                "is_active": book.is_active,
                "is_sample": book.is_sample,
            },
        },
    )


@router.post("/books/{book_id}/edit", response_class=HTMLResponse)
def admin_update_book(
    book_id: int,
    request: Request,
    title: str = Form(default=""),
    author: str = Form(default=""),
    temple: str = Form(default=""),
    category_id: str = Form(default=""),
    language: str = Form(default=""),
    description: str = Form(default=""),
    price: str = Form(default=""),
    stock: str = Form(default="0"),
    is_featured: str | None = Form(default=None),
    is_active: str | None = Form(default=None),
    is_sample: str | None = Form(default=None),
    remove_cover: str | None = Form(default=None),
    cover_file: UploadFile | None = File(default=None),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Save changes to an existing book."""
    if not is_admin_authenticated(request):
        return _unauthorized_post_response(request)
    if not verify_csrf_token(request, csrf_token):
        return _bad_csrf_response(request)

    book = db.scalar(select(Book).where(Book.id == book_id))
    if book is None:
        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"message": "Book not found."},
            status_code=404,
        )

    categories = db.scalars(select(Category).order_by(Category.display_order)).all()
    cleaned, errors = _validate_book_form(
        db, title, author, temple, category_id, language, description, price, stock
    )

    new_cover_path = book.cover_image
    if not errors and cover_file is not None and cover_file.filename:
        try:
            uploaded_path = save_cover_image(cover_file)
            delete_uploaded_cover(book.cover_image)
            new_cover_path = uploaded_path
        except AdminServiceError as exc:
            errors.append(str(exc))
    elif not errors and remove_cover:
        delete_uploaded_cover(book.cover_image)
        new_cover_path = None

    if errors or cleaned is None:
        return templates.TemplateResponse(
            request=request,
            name="admin/book_form.html",
            context={
                "active_nav": "admin",
                "admin_tab": "books",
                "book": book,
                "categories": categories,
                "errors": errors,
                "form_data": {
                    "title": title.strip(),
                    "author": author.strip(),
                    "temple": temple.strip(),
                    "category_id": category_id,
                    "language": language.strip(),
                    "description": description.strip(),
                    "price": price.strip(),
                    "stock": stock.strip(),
                    "is_featured": bool(is_featured),
                    "is_active": bool(is_active),
                    "is_sample": bool(is_sample),
                },
            },
            status_code=400,
        )

    if cleaned["title"] != book.title:
        book.slug = generate_unique_slug(db, cleaned["title"], exclude_book_id=book.id)

    book.title = cleaned["title"]
    book.author = cleaned["author"]
    book.temple = cleaned["temple"]
    book.category_id = cleaned["category_id"]
    book.language = cleaned["language"]
    book.description = cleaned["description"]
    book.price = cleaned["price"]
    book.stock = cleaned["stock"]
    book.cover_image = new_cover_path
    book.is_featured = bool(is_featured)
    book.is_active = bool(is_active)
    book.is_sample = bool(is_sample)

    db.commit()
    add_flash(request, f"Updated '{book.title}'.", "success")
    return RedirectResponse(url="/admin/books", status_code=303)


@router.post("/books/{book_id}/delete")
def admin_delete_book(
    book_id: int,
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Delete a book from the catalogue (order snapshots remain intact via SET NULL)."""
    if not is_admin_authenticated(request):
        return _unauthorized_post_response(request)
    if not verify_csrf_token(request, csrf_token):
        return _bad_csrf_response(request)

    book = db.scalar(select(Book).where(Book.id == book_id))
    if book is None:
        add_flash(request, "Book not found.", "warning")
        return RedirectResponse(url="/admin/books", status_code=303)

    title = book.title
    cover = book.cover_image
    db.delete(book)
    db.commit()
    delete_uploaded_cover(cover)
    add_flash(request, f"Deleted '{title}'.", "info")
    return RedirectResponse(url="/admin/books", status_code=303)


@router.get("/orders", response_class=HTMLResponse)
def admin_orders_list(
    request: Request,
    status: str = Query(default="", max_length=20),
    db: Session = Depends(get_db),
):
    """List orders with optional status filter."""
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=303)

    status_filter = status.strip().lower()
    stmt = select(Order).options(selectinload(Order.items))
    if status_filter in ORDER_STATUSES:
        stmt = stmt.where(Order.status == status_filter)
    else:
        status_filter = ""

    orders = db.scalars(stmt.order_by(Order.created_at.desc(), Order.id.desc())).all()
    return templates.TemplateResponse(
        request=request,
        name="admin/orders.html",
        context={
            "active_nav": "admin",
            "admin_tab": "orders",
            "orders": orders,
            "statuses": ORDER_STATUSES,
            "selected_status": status_filter,
        },
    )


@router.get("/orders/{order_id}", response_class=HTMLResponse)
def admin_order_detail(order_id: int, request: Request, db: Session = Depends(get_db)):
    """View a single order and update its status or notes."""
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=303)

    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id)
    )
    if order is None:
        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"message": "Order not found."},
            status_code=404,
        )

    return templates.TemplateResponse(
        request=request,
        name="admin/order_detail.html",
        context={
            "active_nav": "admin",
            "admin_tab": "orders",
            "order": order,
            "statuses": ORDER_STATUSES,
        },
    )


@router.post("/orders/{order_id}/status")
def admin_update_order_status(
    order_id: int,
    request: Request,
    status: str = Form(default=""),
    admin_notes: str = Form(default=""),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Update order status and restore stock automatically when cancelled."""
    if not is_admin_authenticated(request):
        return _unauthorized_post_response(request)
    if not verify_csrf_token(request, csrf_token):
        return _bad_csrf_response(request)

    try:
        order = update_order_status(
            db,
            order_id=order_id,
            new_status=status.strip().lower(),
            admin_notes=admin_notes,
        )
    except AdminServiceError as exc:
        add_flash(request, str(exc), "danger")
        return RedirectResponse(url=f"/admin/orders/{order_id}", status_code=303)

    msg = f"Order {order.order_number} updated to '{order.status}'."
    if order.status == "cancelled" and order.stock_restored:
        msg += " Stock has been restored."
    add_flash(request, msg, "success")
    return RedirectResponse(url=f"/admin/orders/{order_id}", status_code=303)
