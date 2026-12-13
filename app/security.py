"""Security utilities: CSRF tokens, session flash messages, rate limiting, and input validation."""

from collections import defaultdict, deque
import re
import secrets
from threading import Lock
import time
from fastapi import Request


PHONE_PATTERN = re.compile(r"^\+?\d{10,15}$")
PIN_CODE_PATTERN = re.compile(r"^\d{5,6}$")


def get_csrf_token(request: Request) -> str:
    """Return the session's CSRF token, creating one if absent."""
    token = request.session.get("csrf_token")
    if not token or not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return token


def verify_csrf_token(request: Request, submitted_token: str | None) -> bool:
    """Verify submitted CSRF token against session token in constant time."""
    expected = request.session.get("csrf_token")
    if not expected or not submitted_token:
        return False
    return secrets.compare_digest(str(expected), str(submitted_token))


def add_flash(request: Request, message: str, category: str = "info") -> None:
    """Queue a one-time flash message in the signed session."""
    flashes = list(request.session.get("_flashes", []))
    flashes.append({"message": message, "category": category})
    request.session["_flashes"] = flashes


def pop_flashes(request: Request) -> list[dict[str, str]]:
    """Pop and return all queued flash messages from the session."""
    flashes = request.session.pop("_flashes", [])
    if isinstance(flashes, list):
        return flashes
    return []


def get_cart(request: Request) -> dict[str, int]:
    """Return the sanitized cart mapping {book_id_str: quantity} from session."""
    raw = request.session.get("cart")
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, int] = {}
    for k, v in raw.items():
        try:
            book_id = int(k)
            qty = int(v)
        except (TypeError, ValueError):
            continue
        if book_id > 0 and qty > 0:
            cleaned[str(book_id)] = min(qty, 99)
    return cleaned


def get_cart_count(request: Request) -> int:
    """Return total number of book copies currently in the cart."""
    return sum(get_cart(request).values())


def get_client_ip(request: Request) -> str:
    """Extract client IP address for rate limiting."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def normalize_phone(raw: str) -> str:
    """Strip common separators from a phone number."""
    return re.sub(r"[\s\-()]+", "", raw.strip())


def validate_phone(raw: str) -> tuple[str, str | None]:
    """Validate and normalize a customer phone number."""
    normalized = normalize_phone(raw)
    if not PHONE_PATTERN.match(normalized):
        return "", "Enter a valid 10 to 15 digit phone number."
    return normalized, None


def validate_pin_code(raw: str) -> tuple[str, str | None]:
    """Validate a 5 or 6 digit PIN / postal code."""
    cleaned = raw.strip()
    if not PIN_CODE_PATTERN.match(cleaned):
        return "", "Enter a valid 5 or 6 digit PIN code."
    return cleaned, None


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self) -> None:
        self._buckets: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check_and_record(
        self,
        scope: str,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds) and record attempt if allowed."""
        now = time.monotonic()
        cutoff = now - window_seconds
        bucket_key = (scope, key)
        with self._lock:
            bucket = self._buckets[bucket_key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        """Clear all recorded rate-limit buckets (useful for tests)."""
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()
