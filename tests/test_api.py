"""Интеграционные тесты HTTP API на существующей PostgreSQL."""

import unittest
from collections import defaultdict
from decimal import Decimal

import httpx
from sqlalchemy import create_engine

from app.main import app


class CatalogApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ))

    async def get_json(self, path, **params):
        response = await self.client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_health_home_and_swagger_schema(self):
        self.assertEqual(await self.get_json("/health"), {"status": "ok", "database": "ok"})
        self.assertIn("/docs", (await self.client.get("/")).text)
        swagger = await self.client.get("/docs")
        self.assertEqual(swagger.status_code, 200)
        self.assertIn("SwaggerUIBundle", swagger.text)
        api = await self.get_json("/openapi.json")
        self.assertEqual(set(api["paths"]), {
            "/health", "/search", "/product/{id}", "/api/books",
            "/api/books/{id}", "/api/sources", "/api/stats",
        })
        query = next(parameter for parameter in api["paths"]["/search"]["get"]["parameters"]
                     if parameter["name"] == "q")
        self.assertTrue(query["required"])

    async def test_title_search_is_case_insensitive(self):
        ex = await self.get_json("/search", q="The Dream and the Grace")
        upper = await self.get_json("/search", q="THE DREAM AND THE GRACE")
        self.assertEqual(ex, upper)
        self.assertIn("The Dream and the Grace", {row["title"] for row in ex["items"]})

    async def test_description_and_author_search(self):
        description = await self.get_json("/search", q="addicts' halfway house")
        self.assertIn("Infinite Jest", {row["title"] for row in description["items"]})
        author = await self.get_json("/search", q="DICKENS CHARLES", page_size=100)
        bleak_house = [row for row in author["items"] if row["title"] == "Bleak House"]
        self.assertTrue(bleak_house)
        self.assertTrue(any("dickens" in name.lower() for row in bleak_house for name in row["authors"]))

    async def test_isbn_10_and_13_find_same_book_and_detail_aliases(self):
        short = await self.get_json("/search", q="ISBN: 0-7152-0777-6")
        long = await self.get_json("/api/books", q="9780715207772")
        self.assertEqual(short, long)
        self.assertEqual(short["total"], 1)
        book_id = short["items"][0]["id"]
        detail = await self.get_json(f"/api/books/{book_id}")
        self.assertEqual(detail, await self.get_json(f"/product/{book_id}"))
        self.assertEqual(detail["title"], "The Dream and the Grace")
        self.assertEqual({offer["source_code"] for offer in detail["offers"]}, {"google_books", "internet_archive"})
        self.assertTrue(all(offer["url"].startswith(("http://", "https://")) for offer in detail["offers"]))
        self.assertIsNone(detail["min_price"])
        self.assertEqual(detail["prices_by_currency"], {})
        self.assertTrue(all(offer["price"] is None and offer["currency"] is None for offer in detail["offers"]))

    async def test_pagination_keeps_total_and_uses_stable_order(self):
        first = await self.get_json("/api/books", page_size=3)
        second = await self.get_json("/api/books", page=2, page_size=3)
        together = await self.get_json("/api/books", page_size=6)
        self.assertEqual(first["items"] + second["items"], together["items"])
        self.assertEqual(first["total"], second["total"])
        self.assertFalse({row["id"] for row in first["items"]} & {row["id"] for row in second["items"]})
        last = await self.get_json("/api/books", page=first["total_pages"] + 1, page_size=3)
        self.assertEqual(last["items"], [])
        self.assertEqual(last["total"], first["total"])
        descending = await self.get_json("/api/books", page_size=6, sort="title", order="desc")
        with app.state.engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            ordered_ids = connection.exec_driver_sql(
                "SELECT id FROM public.catalog_books ORDER BY lower(title) DESC, id LIMIT 6"
            ).scalars().all()
        self.assertEqual([book["id"] for book in descending["items"]], ordered_ids)

    async def test_filters_and_year_sort_on_real_editions(self):
        filters = {"q": "9780715207772", "source": "INTERNET_ARCHIVE", "language": "EN", "year": 2001}
        found = await self.get_json("/api/books", **filters)
        self.assertEqual(found["total"], 1)
        self.assertEqual(found["items"][0]["published_year"], 2001)
        for field, value in (("source", "gutenberg"), ("language", "fr"), ("year", 2002)):
            mismatched = await self.get_json("/api/books", **(filters | {field: value}))
            self.assertEqual(mismatched["total"], 0)
        for order, reverse in (("asc", False), ("desc", True)):
            page = await self.get_json("/api/books", sort="year", order=order)
            years = [book["published_year"] for book in page["items"]]
            self.assertEqual(years, sorted(years, reverse=reverse))

    async def test_price_sort_compares_prices_only_inside_currency(self):
        page = await self.get_json("/api/books", sort="price", order="desc", page_size=100)
        groups = defaultdict(list)
        currencies = []
        found_null = False
        for row in page["items"]:
            if row["min_price"] is None:
                found_null = True
                continue
            currency = row["price_currency"]
            self.assertFalse(found_null)
            self.assertEqual(row["min_price"], row["prices_by_currency"][currency])
            currencies.append(currency)
            groups[currency].append(Decimal(row["min_price"]))
        self.assertTrue(found_null)
        self.assertEqual(set(groups), {"GBP", "RUB"})
        self.assertEqual(currencies, sorted(currencies))
        self.assertTrue(all(values == sorted(values, reverse=True) for values in groups.values()))

        selected = await self.get_json("/api/books", sort="price", currency="rub", page_size=100)
        priced = [row for row in selected["items"] if row["min_price"] is not None]
        self.assertTrue(priced)
        self.assertTrue(all(row["price_currency"] == "RUB" for row in priced))
        self.assertEqual(Decimal(priced[0]["min_price"]), Decimal("0"))

    async def test_missing_and_invalid_ids_and_literal_search(self):
        with app.state.engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            excluded = connection.exec_driver_sql(
                "SELECT id FROM public.books WHERE catalog_issue IS NOT NULL ORDER BY id LIMIT 1"
            ).scalar_one()
        for book_id in (excluded, 2_147_483_647):
            self.assertEqual((await self.client.get(f"/api/books/{book_id}")).status_code, 404)
        for path in ("/api/books/0", "/product/abc", "/api/books/2147483648", "/search",
                     "/search?q=%20%20", "/api/books?page=0", "/api/books?page_size=101", "/api/books?sort=other"):
            self.assertEqual((await self.client.get(path)).status_code, 422, path)
        for query in ("zzzz_not_a_book_in_the_catalog_123456789", "%_", "' OR 1=1 --"):
            self.assertEqual(await self.get_json("/search", q=query), {
                "items": [], "total": 0, "page": 1, "page_size": 20, "total_pages": 0,
            })

    async def test_stats_agree_with_live_postgresql(self):
        stats = await self.get_json("/api/stats")
        sources = await self.get_json("/api/sources")
        self.assertEqual(stats["sources"], sources)
        self.assertEqual(stats["source_records"], sum(source["records"] for source in sources))
        self.assertEqual(stats["source_count"], len(sources))
        with app.state.engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            count, description, isbn, image = connection.exec_driver_sql("""
                SELECT count(*), count(*) FILTER (WHERE length(btrim(description)) > 0),
                       count(*) FILTER (WHERE json_array_length(isbns) > 0),
                       count(*) FILTER (WHERE length(btrim(image_url)) > 0)
                FROM public.catalog_books
            """).one()
            shared = connection.exec_driver_sql("""
                SELECT count(*) FROM (
                    SELECT sr.book_id FROM public.source_records sr JOIN public.catalog_books b ON b.id = sr.book_id
                    GROUP BY sr.book_id HAVING count(DISTINCT sr.source_id) > 1
                ) AS q
            """).scalar_one()
        self.assertEqual(stats["catalog_editions"], count)
        self.assertEqual(stats["multi_source_editions"], shared)
        self.assertEqual(tuple(stats["completeness"][key] for key in ("description", "isbns", "image_url")),
                         (description, isbn, image))

    async def test_unavailable_connection_is_reported_without_internal_details(self):
        engine = app.state.engine
        unreachable = create_engine(engine.url.set(host="127.0.0.1", port=1),
                                    connect_args={"connect_timeout": 1})
        app.state.engine = unreachable
        try:
            health = await self.client.get("/health")
            catalog = await self.client.get("/api/books")
        finally:
            app.state.engine = engine
            unreachable.dispose()
        self.assertEqual(health.status_code, 503)
        self.assertEqual(health.json(), {"status": "unavailable", "database": "unavailable"})
        self.assertEqual(catalog.status_code, 503)
        self.assertEqual(catalog.json(), {"detail": "База данных временно недоступна."})


if __name__ == "__main__":
    unittest.main()
