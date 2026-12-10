"""Интеграционные проверки HTML Librarium на рабочей PostgreSQL."""

import unittest
from unittest.mock import patch

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.main import app
from app.ui import safe_url


class LibrariumPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ))

    async def test_main_pages_are_html(self):
        pages = {
            "/": "Мир книг.",
            "/catalog": "Каталог книг",
            "/favorites": "Здесь будут ваши любимые книги",
            "/statistics": "Результаты интеграции",
            "/about": "Как устроена база данных",
        }
        for route, heading in pages.items():
            with self.subTest(route=route):
                response = await self.client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/html", response.headers["content-type"])
                self.assertIn(heading, response.text)
        diagram = await self.client.get("/about/schema.svg")
        self.assertEqual(diagram.status_code, 200)
        self.assertIn("image/svg+xml", diagram.headers["content-type"])

    async def test_catalog_filters_and_empty_state(self):
        response = await self.client.get("/catalog", params={
            "q": "9780715207772", "source": "internet_archive", "year": "2001",
            "language": "en", "sort": "price", "currency": "RUB",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("The Dream and the Grace", response.text)
        self.assertEqual(response.text.count('class="book-card"'), 1)
        self.assertIn("Источник", response.text)
        missing = await self.client.get("/catalog", params={"q": "zzzz_no_matching_edition"})
        self.assertIn("Издания не найдены", missing.text)
        self.assertEqual((await self.client.get("/catalog?q=&year=")).status_code, 200)

    async def test_edition_shows_both_catalogs_and_keeps_api(self):
        search = (await self.client.get("/search", params={"q": "9780715207772"})).json()
        book_id = search["items"][0]["id"]
        html = await self.client.get(f"/books/{book_id}")
        self.assertIn("Найдено в нескольких источниках", html.text)
        self.assertEqual(html.text.count('class="offer-row"'), 2)
        self.assertIn('rel="noopener noreferrer"', html.text)
        self.assertIn("Цена не указана", html.text)
        product = await self.client.get(f"/product/{book_id}")
        self.assertEqual(product.status_code, 200)
        self.assertEqual(len(product.json()["offers"]), 2)

    async def test_responses_distinguish_html_errors_and_json_errors(self):
        for route in ("/not-a-page", "/books/2147483647"):
            response = await self.client.get(route)
            self.assertEqual(response.status_code, 404)
            self.assertIn("text/html", response.headers["content-type"])
            self.assertIn("Librarium", response.text)
        self.assertEqual((await self.client.get("/catalog?year=x")).status_code, 422)
        self.assertEqual((await self.client.get("/product/2147483647")).headers["content-type"], "application/json")
        with patch("app.catalog.list_books", side_effect=SQLAlchemyError("internal detail")):
            failure = await self.client.get("/catalog")
            self.assertEqual(failure.status_code, 500)
            self.assertIn("Не удалось загрузить страницу", failure.text)
            self.assertNotIn("internal detail", failure.text)
        current_engine = app.state.engine
        app.state.engine = None
        try:
            outage = await self.client.get("/catalog")
            self.assertEqual(outage.status_code, 503)
            self.assertIn("Каталог временно недоступен", outage.text)
        finally:
            app.state.engine = current_engine

    async def test_untrusted_markup_and_link_schemes(self):
        search = "<script>alert(1)</script>"
        response = await self.client.get("/catalog", params={"q": search})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(search, response.text)
        self.assertIn("&lt;script&gt;", response.text)
        for link in ("javascript:alert(1)", "//example.org", "https://a@b", "https:\\evil"):
            self.assertIsNone(safe_url(link))
        self.assertEqual(safe_url("http://books.google.com/a", image=True), "https://books.google.com/a")


if __name__ == "__main__":
    unittest.main()

