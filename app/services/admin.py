"""Admin services: authentication, book slugs/images, order status & stock restoration, and sales summary."""

from decimal import Decimal
from io import BytesIO
from pathlib import Path
import re
import secrets
import bcrypt
from fastapi import Request, UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.models import Book, ORDER_STATUSES, Order


ALLOWED_IMAGE_FORMATS = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
}
MAX_COVER_BYTES = 5 * 1024 * 1024  # 5 MB


class AdminServiceError(Exception):
    """Domain error raised by admin operations."""


def verify_admin_credentials(username: str, password: str) -> bool:
    """Verify admin username and bcrypt-hashed password from environment settings."""
    settings = get_settings()
    if not settings.admin_password_hash:
        return False

    username_ok = secrets.compare_digest(username.strip(), settings.admin_username)
    try:
        password_ok = bcrypt.checkpw(
            password.encode("utf-8"),
            settings.admin_password_hash.encode("utf-8"),
        )
    except ValueError:
        return False
    return username_ok and password_ok


def is_admin_authenticated(request: Request) -> bool:
    """Return True if the current session belongs to the authenticated admin."""
    settings = get_settings()
    admin_user = request.session.get("admin_user")
    return bool(
        admin_user
        and isinstance(admin_user, str)
        and secrets.compare_digest(admin_user, settings.admin_username)
    )


def slugify(text: str) -> str:
    """Convert a book title into a URL-safe lowercase slug."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return cleaned or "book"


def generate_unique_slug(
    db: Session,
    title: str,
    exclude_book_id: int | None = None,
) -> str:
    """Generate a unique slug for a Book record."""
    base = slugify(title)[:220]
    candidate = base
    suffix = 2
    while True:
        stmt = select(Book.id).where(Book.slug == candidate)
        if exclude_book_id is not None:
            stmt = stmt.where(Book.id != exclude_book_id)
        if db.scalar(stmt) is None:
            return candidate
        candidate = f"{base}-{suffix}"
        suffix += 1


def save_cover_image(upload: UploadFile) -> str:
    """Validate an uploaded image using Pillow and save it to UPLOAD_DIR."""
    raw_bytes = upload.file.read(MAX_COVER_BYTES + 1)
    if not raw_bytes:
        raise AdminServiceError("Uploaded cover image file is empty.")
    if len(raw_bytes) > MAX_COVER_BYTES:
        raise AdminServiceError("Cover image must be 5 MB or smaller.")

    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            img.verify()
        with Image.open(BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ALLOWED_IMAGE_FORMATS:
                raise AdminServiceError("Cover image must be a JPG, PNG, or WEBP file.")
            ext = ALLOWED_IMAGE_FORMATS[fmt]
    except (UnidentifiedImageError, OSError):
        raise AdminServiceError("Uploaded file is not a valid JPG, PNG, or WEBP image.")

    settings = get_settings()
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    filename = f"cover_{secrets.token_hex(16)}{ext}"
    dest_path = upload_dir / filename
    dest_path.write_bytes(raw_bytes)
    return f"/static/uploads/{filename}"


def delete_uploaded_cover(cover_path: str | None) -> None:
    """Remove a previously uploaded cover image inside UPLOAD_DIR if present."""
    if not cover_path or not cover_path.startswith("/static/uploads/"):
        return
    filename = Path(cover_path).name
    if not filename or filename == ".gitkeep":
        return
    settings = get_settings()
    target = Path(settings.upload_dir) / filename
    if target.is_file():
        target.unlink(missing_ok=True)


def update_order_status(
    db: Session,
    order_id: int,
    new_status: str,
    admin_notes: str | None = None,
) -> Order:
    """Update an order's status and restore book stock once when cancelled."""
    if new_status not in ORDER_STATUSES:
        raise AdminServiceError("Invalid order status.")

    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id)
    )
    if order is None:
        raise AdminServiceError("Order not found.")

    if order.status == "cancelled" and new_status != "cancelled":
        raise AdminServiceError(
            "A cancelled order cannot be reopened because its stock has already been restored."
        )

    if new_status == "cancelled" and not order.stock_restored:
        for item in order.items:
            if item.book_id is not None:
                db.execute(
                    update(Book)
                    .where(Book.id == item.book_id)
                    .values(stock=Book.stock + item.quantity)
                )
        order.stock_restored = True

    order.status = new_status
    if admin_notes is not None:
        order.admin_notes = admin_notes.strip() or None

    db.commit()
    db.refresh(order)
    return order


def get_sales_summary(db: Session) -> dict:
    """Aggregate order counts and revenue metrics for the admin dashboard."""
    rows = db.execute(
        select(
            Order.status,
            func.count(Order.id),
            func.coalesce(func.sum(Order.total_amount), 0),
        ).group_by(Order.status)
    ).all()

    status_counts = {status: 0 for status in ORDER_STATUSES}
    status_totals = {status: Decimal("0.00") for status in ORDER_STATUSES}

    for status, count, amount in rows:
        if status in status_counts:
            status_counts[status] = int(count)
            status_totals[status] = Decimal(str(amount))

    total_orders = sum(status_counts.values())
    active_orders = total_orders - status_counts["cancelled"]
    active_revenue = sum(
        status_totals[s] for s in ("placed", "paid", "shipped", "delivered")
    )
    confirmed_revenue = sum(
        status_totals[s] for s in ("paid", "shipped", "delivered")
    )

    return {
        "total_orders": total_orders,
        "active_orders": active_orders,
        "cancelled_orders": status_counts["cancelled"],
        "active_revenue": active_revenue,
        "confirmed_revenue": confirmed_revenue,
        "pending_revenue": status_totals["placed"],
        "status_counts": status_counts,
    }
