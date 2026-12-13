"""Shared Jinja2 template configuration."""

from pathlib import Path
from fastapi.templating import Jinja2Templates

from app.config import get_settings
from app.security import get_cart_count, get_csrf_token, pop_flashes


TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.globals["low_stock_threshold"] = get_settings().low_stock_threshold
templates.env.globals["csrf_token"] = get_csrf_token
templates.env.globals["cart_count"] = get_cart_count
templates.env.globals["pop_flashes"] = pop_flashes
