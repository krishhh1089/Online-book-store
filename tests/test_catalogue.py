"""Tests for customer catalogue browsing, search, filters, and book detail pages."""


def test_home_page_lists_all_five_categories_and_featured_books(client):
    response = client.get("/")
    assert response.status_code == 200
    for category_name in (
        "Scriptures",
        "Temples",
        "Himalayas",
        "Pilgrimage guides",
        "Stories and saints",
    ):
        assert category_name in response.text
    assert "Pashupatinath: Sacred Stone and Living River" in response.text
    assert "Sample" in response.text


def test_search_by_title_author_and_temple(client):
    by_temple = client.get("/books", params={"q": "Muktinath"})
    assert by_temple.status_code == 200
    assert "Muktinath: Shrine of Liberation in Mustang" in by_temple.text

    by_author = client.get("/books", params={"q": "Asha Shakya"})
    assert by_author.status_code == 200
    assert "Swayambhunath and the Mandala of Kathmandu" in by_author.text

    by_title = client.get("/books", params={"q": "Kedarnath"})
    assert by_title.status_code == 200
    assert "Kedarnath &amp; Panch Kedar Yatra Handbook" in by_title.text


def test_filter_by_category_language_and_price(client):
    res = client.get(
        "/books",
        params={
            "category": "temples",
            "language": "English",
            "min_price": "500",
            "max_price": "600",
        },
    )
    assert res.status_code == 200
    assert "Pashupatinath: Sacred Stone and Living River" in res.text
    assert "Swayambhunath and the Mandala of Kathmandu" in res.text
    assert "Muktinath: Shrine of Liberation in Mustang" not in res.text


def test_invalid_price_filter_shows_warning_gracefully(client):
    res = client.get("/books", params={"min_price": "700", "max_price": "200"})
    assert res.status_code == 200
    assert "Minimum price cannot exceed maximum price." in res.text


def test_book_detail_and_missing_slug_404(client):
    ok = client.get("/books/pashupatinath-sacred-stone-and-living-river")
    assert ok.status_code == 200
    assert "540.00" in ok.text
    assert "Pashupatinath Temple" in ok.text

    missing = client.get("/books/nonexistent-temple-book")
    assert missing.status_code == 404
