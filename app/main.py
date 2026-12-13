"""FastAPI application entrypoint."""

from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.config import get_settings
from app.database import SessionLocal, get_db, init_db
from app.models import Book, Category, Order
from app.routers import admin, cart, catalogue, chat, checkout
from app.seed import seed_database


STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Ensure upload directory, database tables, and baseline categories/sample data exist."""
    settings = get_settings()
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    init_db()
    with SessionLocal() as db:
        seed_database(db)
    yield


settings = get_settings()

app = FastAPI(
    title="Himalayan Temple Books",
    description="Online bookstore for religious and Himalayan books centred on temples.",
    lifespan=lifespan,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie=settings.session_cookie_name,
    max_age=settings.session_max_age_seconds,
    same_site="lax",
    https_only=settings.is_production,
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.include_router(catalogue.router)
app.include_router(cart.router)
app.include_router(checkout.router)
app.include_router(admin.router)
app.include_router(chat.router)


@app.get("/health")
def health_check(db: Session = Depends(get_db)) -> dict:
    """Verify database connectivity and return record counts."""
    categories_count = db.scalar(select(func.count(Category.id))) or 0
    books_count = db.scalar(select(func.count(Book.id))) or 0
    orders_count = db.scalar(select(func.count(Order.id))) or 0
    return {
        "status": "ok",
        "categories": categories_count,
        "books": books_count,
        "orders": orders_count,
    }
