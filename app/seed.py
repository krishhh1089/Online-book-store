"""Database seeding utility and password-hashing helper.

Usage:
    python -m app.seed
    python -m app.seed --hash-password "your-admin-password"
"""

import argparse
from decimal import Decimal
import bcrypt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal, init_db
from app.models import Book, Category


CATEGORIES = [
    {
        "name": "Scriptures",
        "slug": "scriptures",
        "description": "Sacred texts, Upanishads, Mahatmyas, and temple liturgy editions.",
        "display_order": 1,
    },
    {
        "name": "Temples",
        "slug": "temples",
        "description": "Histories, architecture, and living traditions of Himalayan shrines.",
        "display_order": 2,
    },
    {
        "name": "Himalayas",
        "slug": "himalayas",
        "description": "Sacred geography, rivers, peaks, and spiritual heritage of the Himalayas.",
        "display_order": 3,
    },
    {
        "name": "Pilgrimage guides",
        "slug": "pilgrimage-guides",
        "description": "Practical yatra handbooks, route maps, and temple etiquette.",
        "display_order": 4,
    },
    {
        "name": "Stories and saints",
        "slug": "stories-and-saints",
        "description": "Biographies of sages, yogis, and folk tales around sacred shrines.",
        "display_order": 5,
    },
]

# Clearly marked sample catalogue entries for local development and demonstration.
SAMPLE_BOOKS = [
    {
        "title": "Pashupatinath: Sacred Stone and Living River",
        "slug": "pashupatinath-sacred-stone-and-living-river",
        "author": "Dr. Madhav Prasad Ghimire",
        "temple": "Pashupatinath Temple",
        "category_slug": "temples",
        "language": "English",
        "description": (
            "[SAMPLE DATA] An illustrated architectural and ritual history of the Pashupatinath "
            "temple complex on the banks of the Bagmati River in Kathmandu, covering Licchavi "
            "inscriptions, daily puja traditions, and Maha Shivaratri observances."
        ),
        "price": Decimal("540.00"),
        "stock": 14,
        "is_featured": True,
    },
    {
        "title": "Nepala Mahatmya: Sanskrit Text with English Translation",
        "slug": "nepala-mahatmya-sanskrit-english",
        "author": "Acharya Vishwanath Sharma",
        "temple": "Pashupatinath Temple",
        "category_slug": "scriptures",
        "language": "Sanskrit",
        "description": (
            "[SAMPLE DATA] Critical Sanskrit edition of the Nepala Mahatmya from the Skanda "
            "Purana with verse-by-verse English commentary praising the shrines of Pashupati, "
            "Guhyeshwari, and Changunarayan."
        ),
        "price": Decimal("620.00"),
        "stock": 9,
        "is_featured": True,
    },
    {
        "title": "Kedarnath & Panch Kedar Yatra Handbook",
        "slug": "kedarnath-panch-kedar-yatra-handbook",
        "author": "Swami Tapovananda",
        "temple": "Kedarnath Temple",
        "category_slug": "pilgrimage-guides",
        "language": "English",
        "description": (
            "[SAMPLE DATA] Practical pilgrimage guide to Kedarnath, Madhyamaheshwar, Tungnath, "
            "Rudranath, and Kalpeshwar—including seasonal opening dates, trail notes, altitude "
            "preparation, and traditional temple hymns."
        ),
        "price": Decimal("390.00"),
        "stock": 18,
        "is_featured": True,
    },
    {
        "title": "Muktinath: Shrine of Liberation in Mustang",
        "slug": "muktinath-shrine-of-liberation-in-mustang",
        "author": "Lama Karma Dorje",
        "temple": "Muktinath Temple",
        "category_slug": "temples",
        "language": "Nepali",
        "description": (
            "[SAMPLE DATA] Explores Chumig Gyatsa (Muktinath), revered alike by Vaishnava "
            "pilgrims and Himalayan Buddhists, with chapters on the 108 waterspouts, Jwala Mai "
            "eternal flame, and Kali Gandaki shaligrams."
        ),
        "price": Decimal("460.00"),
        "stock": 4,
        "is_featured": True,
    },
    {
        "title": "Badrinath Dham & the Alaknanda Valley",
        "slug": "badrinath-dham-and-the-alaknanda-valley",
        "author": "Pt. Harishchandra Nautiyal",
        "temple": "Badrinath Temple",
        "category_slug": "himalayas",
        "language": "Hindi",
        "description": (
            "[SAMPLE DATA] A chronicle of Garhwal's sacred geography along the Alaknanda river, "
            "tracing Adi Shankaracharya's restoration of Badrinath, Tapt Kund, and nearby "
            "Nar-Narayan peaks."
        ),
        "price": Decimal("350.00"),
        "stock": 11,
        "is_featured": False,
    },
    {
        "title": "Swayambhunath and the Mandala of Kathmandu",
        "slug": "swayambhunath-and-the-mandala-of-kathmandu",
        "author": "Asha Shakya",
        "temple": "Swayambhunath Stupa",
        "category_slug": "temples",
        "language": "English",
        "description": (
            "[SAMPLE DATA] Examines the Swayambhu Purana legend of the primordial lotus in the "
            "Kathmandu Valley lake, stupa symbolism, Harati Ajima shrine, and Newar monastic art."
        ),
        "price": Decimal("580.00"),
        "stock": 7,
        "is_featured": False,
    },
    {
        "title": "Kailash Mansarovar: Footsteps Around the Sacred Peak",
        "slug": "kailash-mansarovar-footsteps-around-sacred-peak",
        "author": "Swami Pranavananda",
        "temple": "Mount Kailash",
        "category_slug": "himalayas",
        "language": "English",
        "description": (
            "[SAMPLE DATA] Classic account of the outer parikrama around Mount Kailash and Lake "
            "Mansarovar, blending geographical observation with Hindu, Buddhist, Jain, and Bon "
            "devotional perspectives."
        ),
        "price": Decimal("690.00"),
        "stock": 3,
        "is_featured": True,
    },
    {
        "title": "Saints of the High Passes: Lives of Himalayan Yogis",
        "slug": "saints-of-the-high-passes",
        "author": "Meera Joshi",
        "temple": "Tungnath Temple",
        "category_slug": "stories-and-saints",
        "language": "English",
        "description": (
            "[SAMPLE DATA] Collected stories of Himalayan renunciates, Milarepa's caves, and "
            "wanderers of Garhwal and Dolpo who kept quiet shrines alive through winter snows."
        ),
        "price": Decimal("320.00"),
        "stock": 15,
        "is_featured": False,
    },
    {
        "title": "Devi Bhagavatam: Hymns of Guhyeshwari & Shakti Peethas",
        "slug": "devi-bhagavatam-guhyeshwari-shakti-peethas",
        "author": "Pandit Raghavendra Shastri",
        "temple": "Guhyeshwari Temple",
        "category_slug": "scriptures",
        "language": "Hindi",
        "description": (
            "[SAMPLE DATA] Selected chapters and stotras from the Devi Bhagavatam relating to "
            "the Himalayan Shakti Peethas, including Guhyeshwari, Manakamana, and Jwalaji."
        ),
        "price": Decimal("480.00"),
        "stock": 2,
        "is_featured": False,
    },
    {
        "title": "Char Dham & Muktinath Companion Guide",
        "slug": "char-dham-and-muktinath-companion-guide",
        "author": "Rameshwar Adhikari",
        "temple": "Janaki Mandir",
        "category_slug": "pilgrimage-guides",
        "language": "Nepali",
        "description": (
            "[SAMPLE DATA] Bilingual pilgrim planner connecting Janakpur's Janaki Mandir, "
            "Kathmandu's Pashupatinath, Muktinath, and Uttarakhand Char Dham shrines with "
            "packing checklists and temple customs."
        ),
        "price": Decimal("295.00"),
        "stock": 20,
        "is_featured": False,
    },
]


def seed_database(db: Session) -> dict[str, int]:
    """Idempotently seed categories and clearly marked sample books."""
    categories_added = 0
    books_added = 0

    slug_to_category: dict[str, Category] = {}
    for cat_data in CATEGORIES:
        existing = db.scalar(select(Category).where(Category.slug == cat_data["slug"]))
        if existing is None:
            existing = Category(**cat_data)
            db.add(existing)
            db.flush()
            categories_added += 1
        slug_to_category[cat_data["slug"]] = existing

    for book_data in SAMPLE_BOOKS:
        existing_book = db.scalar(select(Book).where(Book.slug == book_data["slug"]))
        if existing_book is None:
            category = slug_to_category[book_data["category_slug"]]
            book = Book(
                title=book_data["title"],
                slug=book_data["slug"],
                author=book_data["author"],
                temple=book_data["temple"],
                category_id=category.id,
                language=book_data["language"],
                description=book_data["description"],
                price=book_data["price"],
                stock=book_data["stock"],
                cover_image=None,
                is_featured=book_data["is_featured"],
                is_active=True,
                is_sample=True,
            )
            db.add(book)
            books_added += 1

    db.commit()
    return {"categories_added": categories_added, "books_added": books_added}


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed database or hash admin password.")
    parser.add_argument(
        "--hash-password",
        dest="password",
        help="Generate a bcrypt password hash for ADMIN_PASSWORD_HASH.",
    )
    args = parser.parse_args()

    if args.password:
        print(hash_password(args.password))
        return

    init_db()
    with SessionLocal() as db:
        result = seed_database(db)
        total_cats = len(db.scalars(select(Category)).all())
        total_books = len(db.scalars(select(Book)).all())

    print(
        f"Seed complete: added {result['categories_added']} categories (total {total_cats}), "
        f"added {result['books_added']} sample books (total {total_books})."
    )


if __name__ == "__main__":
    main()
