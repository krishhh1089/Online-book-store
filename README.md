# Himalayan Temple Books

An online bookstore built with **FastAPI**, **SQLAlchemy**, **Jinja2**, and **plain CSS** for religious and Himalayan books centred on temples.

## Features

### Customer Storefront
- **Home Page**: Featured books and five categories (*Scriptures*, *Temples*, *Himalayas*, *Pilgrimage guides*, *Stories and saints*).
- **Search & Filter**: Search by book title, author, or temple; filter by category, language, and price range.
- **Book Detail Page**: Cover image (with temple SVG fallback), description, price, live stock badge, and related titles.
- **Cart & Checkout**: Session-backed cart, delivery details (name, phone, address, PIN code), and payment via **Cash on Delivery (COD)** or **UPI** (manual admin confirmation).
- **Concurrency-Safe Inventory**: Atomic conditional `UPDATE` inside database transactions prevents overselling when concurrent customers race for the last copy.
- **Order Tracking**: Customers look up order status (`placed`, `paid`, `shipped`, `delivered`, `cancelled`) using their order number and phone number.
- **Mobile-First Design**: Warm saffron and cream theme using plain CSS with zero JavaScript frameworks.

### Admin Dashboard
- **Secure Login**: Environment-configured username and `bcrypt`-hashed password, CSRF protection, and login rate limiting.
- **Book Management**: Add, edit, and delete books with Pillow-validated cover image uploads (`JPG`, `PNG`, `WEBP`, up to 5 MB).
- **Order Management**: Filter orders by status, confirm UPI payments, update status (`placed`, `paid`, `shipped`, `delivered`, `cancelled`), and automatically restore stock once on cancellation.
- **Inventory & Sales**: Low-stock alert list and active/confirmed/pending sales summary.

## Sample Data Notice

Running `python -m app.seed` (or starting the app against an empty database) seeds 5 categories and 10 **sample** books clearly marked with `is_sample=True`, a visible **Sample** badge in the storefront/admin UI, and `[SAMPLE DATA]` in each description.

## Local Development Setup

1. **Create and activate a virtual environment**:
   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   ```
   *(On Linux/macOS: `python3 -m venv .venv && source .venv/bin/activate`)*

2. **Install dependencies**:
   ```powershell
   pip install -r requirements.txt
   ```

3. **Configure environment variables**:
   ```powershell
   Copy-Item .env.example .env
   ```
   Generate a `SECRET_KEY` and an admin password hash, then paste them into `.env`:
   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   python -m app.seed --hash-password "choose-a-strong-password"
   ```
   Update `.env`:
   - `SECRET_KEY=<generated-secret>`
   - `ADMIN_USERNAME=admin`
   - `ADMIN_PASSWORD_HASH=<generated-bcrypt-hash>`
   - `UPI_ID=<your-upi-id>`
   - `DATABASE_URL=sqlite:///./books_nepal.db` (default for local dev)

4. **Initialize and seed the database** (optional; also runs automatically on app startup):
   ```powershell
   python -m app.seed
   ```

5. **Run the development server**:
   ```powershell
   uvicorn app.main:app --reload
   ```
   - Storefront: `http://127.0.0.1:8000/`
   - Track Order: `http://127.0.0.1:8000/track`
   - Admin Dashboard: `http://127.0.0.1:8000/admin`
   - Health Check: `http://127.0.0.1:8000/health`

## Running Tests

Run the full `pytest` suite covering catalogue search/filters, cart/checkout validation, CSRF, rate limiting, concurrent stock reservation, order tracking, and admin security/stock restoration:

```powershell
pytest -v
```

## Production Deployment (PostgreSQL)

1. **Provision PostgreSQL** and create a database/user:
   ```sql
   CREATE DATABASE himalayan_books;
   ```
2. **Set production environment variables** (do not commit `.env`):
   ```env
   ENVIRONMENT=production
   DATABASE_URL=postgresql+psycopg2://dbuser:strongpassword@db-host:5432/himalayan_books
   SECRET_KEY=<long-random-secret>
   ADMIN_USERNAME=admin
   ADMIN_PASSWORD_HASH=<bcrypt-hash>
   UPI_ID=yourstore@upi
   UPI_PAYEE_NAME=Himalayan Temple Books
   UPLOAD_DIR=/var/lib/himalayan-books/uploads
   LOW_STOCK_THRESHOLD=5
   ```
   - `ENVIRONMENT=production` enables `https_only` on session cookies; serve the app behind HTTPS (e.g., Nginx or Caddy reverse proxy).
   - Mount `UPLOAD_DIR` on persistent storage and ensure `/static/uploads` is served or mapped to `UPLOAD_DIR` (if `UPLOAD_DIR` is outside `app/static/uploads`, configure your reverse proxy or keep `UPLOAD_DIR=app/static/uploads` on a persistent volume).
3. **Seed initial categories** (or run `python -m app.seed` once):
   ```bash
   python -m app.seed
   ```
4. **Start the ASGI server** behind Nginx/Caddy:
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2
   ```
   *(Note: the built-in in-memory rate limiter is per-worker process; for multi-worker deployments behind Nginx, also configure `limit_req` at the reverse proxy level.)*

## Live Customer Support Chat

- **Customer Widget**: Floating support chat button on all storefront pages (`app/static/js/chat_widget.js` + `app/templates/base.html`) using the native browser `WebSocket` API. Collects name and email for guests, auto-fills session-identified customers, and shows connection status, unread badge, typing indicators, and persisted message history.
- **Admin Support Dashboard (`/admin/chat`)**: Real-time two-pane console (`app/templates/admin/chat.html` + `app/static/js/admin_chat.js`) protected by existing admin session authentication, supporting live conversation list updates, unread counters, agent assignment, and closing/reopening threads.
- **Database Tables**: `chat_conversations`, `chat_messages`, and `chat_participants` in `app/models.py`.
- **Chat Endpoints**:
  - `POST /chat/conversations`
  - `GET /chat/conversations/{conversation_id}/messages`
  - `WebSocket /ws/customer/{conversation_id}`
  - `WebSocket /ws/agent/{conversation_id}`
  - `WebSocket /ws/admin/lobby`
  - `GET /admin/chat`, `POST /admin/chat/{conversation_id}/assign`, `POST /admin/chat/{conversation_id}/status`
