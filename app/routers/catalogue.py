"""Customer catalogue routes: home page, search/filter listing, and book detail."""

from decimal import Decimal, InvalidOperation
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import Book, Category
from app.templating import templates

router = APIRouter(tags=["catalogue"])


def _escape_like(value: str) -> str:
    """Escape SQL LIKE wildcards so user queries match literal characters."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _parse_non_negative_decimal(raw: str | None, label: str) -> tuple[Decimal | None, str | None]:
    """Parse an optional form string into a non-negative Decimal."""
    if raw is None:
        return None, None
    cleaned = raw.strip()
    if not cleaned:
        return None, None
    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None, f"{label} must be a valid number."
    if not parsed.is_finite() or parsed < 0:
        return None, f"{label} must be zero or greater."
    return parsed, None


@router.get("/", response_class=HTMLResponse)
def home_page(request: Request, db: Session = Depends(get_db)):
    """Render home page with featured books and the five temple/scripture categories."""
    category_rows = db.execute(
        select(Category, func.count(Book.id).label("book_count"))
        .outerjoin(
            Book,
            and_(Book.category_id == Category.id, Book.is_active.is_(True)),
        )
        .group_by(Category.id)
        .order_by(Category.display_order, Category.id)
    ).all()

    categories_with_counts = [
        {"category": cat, "book_count": count} for cat, count in category_rows
    ]

    featured_books = db.scalars(
        select(Book)
        .options(joinedload(Book.category))
        .where(Book.is_active.is_(True), Book.is_featured.is_(True))
        .order_by(Book.created_at.desc(), Book.id.asc())
        .limit(6)
    ).all()

    has_sample_books = any(book.is_sample for book in featured_books)

    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "active_nav": "home",
            "categories_with_counts": categories_with_counts,
            "featured_books": featured_books,
            "has_sample_books": has_sample_books,
        },
    )


@router.get("/books", response_class=HTMLResponse)
def list_books(
    request: Request,
    q: str = Query(default="", max_length=120),
    category: str = Query(default="", max_length=100),
    language: str = Query(default="", max_length=80),
    min_price: str | None = Query(default=None, max_length=20),
    max_price: str | None = Query(default=None, max_length=20),
    db: Session = Depends(get_db),
):
    """Search books by title/author/temple and filter by category, language, and price."""
    query_text = q.strip()
    category_slug = category.strip()
    language_filter = language.strip()

    categories = db.scalars(
        select(Category).order_by(Category.display_order, Category.id)
    ).all()
    languages = db.scalars(
        select(Book.language)
        .where(Book.is_active.is_(True))
        .distinct()
        .order_by(Book.language)
    ).all()

    errors: list[str] = []
    min_val, min_err = _parse_non_negative_decimal(min_price, "Minimum price")
    if min_err:
        errors.append(min_err)

    max_val, max_err = _parse_non_negative_decimal(max_price, "Maximum price")
    if max_err:
        errors.append(max_err)

    if min_val is not None and max_val is not None and min_val > max_val:
        errors.append("Minimum price cannot exceed maximum price.")
        min_val = None
        max_val = None

    stmt = (
        select(Book)
        .options(joinedload(Book.category))
        .where(Book.is_active.is_(True))
    )

    selected_category: Category | None = None
    if category_slug:
        selected_category = next((c for c in categories if c.slug == category_slug), None)
        if selected_category is not None:
            stmt = stmt.where(Book.category_id == selected_category.id)
        else:
            errors.append("Selected category was not found; showing all categories.")

    if query_text:
        pattern = f"%{_escape_like(query_text)}%"
        stmt = stmt.where(
            or_(
                Book.title.ilike(pattern, escape="\\"),
                Book.author.ilike(pattern, escape="\\"),
                Book.temple.ilike(pattern, escape="\\"),
            )
        )

    if language_filter:
        stmt = stmt.where(func.lower(Book.language) == language_filter.lower())

    if min_val is not None:
        stmt = stmt.where(Book.price >= min_val)

    if max_val is not None:
        stmt = stmt.where(Book.price <= max_val)

    books = db.scalars(stmt.order_by(Book.is_featured.desc(), Book.title.asc())).all()

    return templates.TemplateResponse(
        request=request,
        name="books.html",
        context={
            "active_nav": "books",
            "search_query": query_text,
            "books": books,
            "categories": categories,
            "languages": languages,
            "selected_category": selected_category,
            "filter_error": " ".join(errors) if errors else None,
            "filters": {
                "q": query_text,
                "category": selected_category.slug if selected_category else "",
                "language": language_filter,
                "min_price": (min_price or "").strip(),
                "max_price": (max_price or "").strip(),
            },
        },
    )


@router.get("/books/{slug}", response_class=HTMLResponse)
def book_detail(slug: str, request: Request, db: Session = Depends(get_db)):
    """Display full book details, cover image, price, stock status, and related books."""
    book = db.scalar(
        select(Book)
        .options(joinedload(Book.category))
        .where(Book.slug == slug, Book.is_active.is_(True))
    )
    if book is None:
        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"message": "This book could not be found or is no longer listed."},
            status_code=404,
        )

    related_books = db.scalars(
        select(Book)
        .options(joinedload(Book.category))
        .where(
            Book.is_active.is_(True),
            Book.category_id == book.category_id,
            Book.id != book.id,
        )
        .order_by(Book.is_featured.desc(), Book.id.asc())
        .limit(3)
    ).all()

    return templates.TemplateResponse(
        request=request,
        name="book_detail.html",
        context={
            "active_nav": "books",
            "book": book,
            "related_books": related_books,
        },
    )
