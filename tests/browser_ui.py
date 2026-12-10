"""Проверка интерфейса и создание скриншотов в установленном Microsoft Edge."""

import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright


BASE_URL = os.getenv("LIBRARIUM_TEST_URL", "http://127.0.0.1:8000").rstrip("/")
SCREENSHOTS = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
VIEWPORTS = ((1920, 1080), (1440, 900), (1280, 800), (768, 1024), (390, 844))


def load(page, path, status=200):
    response = page.goto(BASE_URL + path, wait_until="domcontentloaded")
    assert response is not None and response.status == status, (path, response)
    page.evaluate("document.fonts.ready")


def screenshot(page, name, full_page=True):
    page.evaluate("""async () => {
        const images = [...document.querySelectorAll('main img')];
        images.forEach(img => { img.loading = 'eager'; });
        await Promise.race([
            Promise.all(images.map(img => img.decode().catch(() => {}))),
            new Promise(resolve => setTimeout(resolve, 3500)),
        ]);
    }""")
    page.screenshot(path=SCREENSHOTS / f"{name}.png", full_page=full_page, animations="disabled", timeout=25000)


def assert_width(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), page.url


def verify_links(page, paths):
    for path in sorted(paths):
        response = page.request.get(BASE_URL + path, timeout=10000)
        assert response.ok, (path, response.status)


def main():
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
        errors = []
        paths = set()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" and message.location.get("url", "").startswith(BASE_URL + "/static/librarium.js") else None)
        response = page.request.get(BASE_URL + "/search?q=9780715207772")
        assert response.ok
        book = response.json()["items"][0]
        edition_path = f"/books/{book['id']}"
        assert book["title"] == "The Dream and the Grace"

        load(page, "/")
        expect(page.locator("h1")).to_contain_text("Мир книг.")
        assert 8 <= page.locator(".discover-grid .book-card").count() <= 12
        titles = page.locator(".discover-grid h3").all_inner_texts()
        assert len(titles) == len(set(titles))
        screenshot(page, "home")
        page.locator("#hero-query").fill("The Dream and the Grace")
        page.get_by_role("button", name="Найти книгу").click()
        expect(page.locator(".catalog-grid")).to_contain_text(book["title"])
        assert parse_qs(urlsplit(page.url).query)["q"] == ["The Dream and the Grace"]

        for q, title in (("addicts' halfway house", "Infinite Jest"), ("DICKENS CHARLES", "Bleak House"),
                         ("ISBN 0-7152-0777-6", book["title"])):
            load(page, "/catalog?" + urlencode({"q": q, "page_size": 100}))
            assert page.locator(".catalog-grid .book-card").filter(has_text=title).count(), q

        load(page, "/catalog")
        expect(page.locator(".catalog-grid .book-card")).to_have_count(20)
        screenshot(page, "catalog")
        first = page.locator(".book-copy h3").first.inner_text()
        page.get_by_role("link", name="Страница 2", exact=True).click()
        expect(page.locator(".pagination [aria-current=page]")).to_have_text("2")
        assert page.locator(".book-copy h3").first.inner_text() != first
        page.go_back(wait_until="domcontentloaded")
        expect(page.locator(".pagination [aria-current=page]")).to_have_text("1")
        page.go_forward(wait_until="domcontentloaded")
        expect(page.locator(".pagination [aria-current=page]")).to_have_text("2")

        page.locator("#catalog-query").fill("9780715207772")
        page.locator("#source").select_option("internet_archive")
        page.locator("#language").select_option("en")
        page.locator("#year").select_option("2001")
        page.get_by_role("button", name="Применить фильтры").click()
        expect(page.locator(".catalog-grid .book-card")).to_have_count(1)
        query = parse_qs(urlsplit(page.url).query)
        assert "page" not in query and query["source"] == ["internet_archive"] and query["year"] == ["2001"]
        page.locator("#sort").select_option("year")
        expect(page).to_have_url(re.compile(r"sort=year"))
        screenshot(page, "search")
        page.locator(".book-card [data-favorite]").click()
        expect(page.locator("[data-favorite-count]")).to_have_text("1")
        page.locator(".book-copy h3 a").click()
        expect(page.locator("h1")).to_have_text(book["title"])
        expect(page.locator(".offer-row")).to_have_count(2)
        expect(page.locator(".offer-row").first).to_contain_text("Цена не указана")
        expect(page.locator(".bibliography")).to_contain_text("Английский")
        expect(page.locator(".edition-actions [data-favorite]")).to_have_attribute("aria-pressed", "true")
        assert all(value == "_blank" for value in page.locator(".offer-row a").evaluate_all("(links) => links.map(a => a.target)"))
        screenshot(page, "edition")
        page.locator(".edition-actions [data-favorite]").click()
        expect(page.locator("[data-favorite-count]")).to_have_text("0")
        page.locator(".edition-actions [data-favorite]").click()

        load(page, "/favorites")
        expect(page.locator("[data-favorites-grid] .book-card")).to_have_count(1)
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("[data-favorites-grid] .book-card")).to_have_count(1)
        screenshot(page, "favorites")
        page.get_by_role("button", name="Очистить избранное").click()
        expect(page.get_by_role("dialog")).to_be_visible()
        page.get_by_role("button", name="Отмена").click()
        expect(page.locator("[data-favorites-grid] .book-card")).to_have_count(1)
        page.get_by_role("button", name="Очистить избранное").click()
        page.get_by_role("button", name="Очистить", exact=True).click()
        expect(page.get_by_text("Здесь будут ваши любимые книги")).to_be_visible()

        load(page, "/catalog?sort=price&currency=RUB")
        assert "RUB" in page.locator(".book-card .book-price").first.inner_text()
        assert "0" in page.locator(".book-card .book-price").first.inner_text()
        load(page, "/catalog?q=zzzzz_no_match")
        expect(page.get_by_text("Издания не найдены")).to_be_visible()
        load(page, "/books/2147483647", 404)
        expect(page.get_by_text("Издание не найдено")).to_be_visible()

        stats = page.request.get(BASE_URL + "/api/stats").json()
        load(page, "/statistics")
        for key in ("source_records", "catalog_editions", "multi_source_editions"):
            assert int(page.locator(f"[data-metric={key}]").inner_text().replace("\xa0", "")) == stats[key]
        expect(page.locator(".examples")).to_contain_text(book["title"])
        screenshot(page, "statistics")

        load(page, "/about")
        expect(page.get_by_alt_text("ER-диаграмма пяти таблиц и их связей")).to_be_visible()
        assert page.request.get(BASE_URL + "/about/schema.svg").ok
        screenshot(page, "about")

        for width, height in VIEWPORTS:
            page.set_viewport_size({"width": width, "height": height})
            for path in ("/", "/catalog", edition_path, "/favorites", "/statistics", "/about"):
                load(page, path)
                assert_width(page)
                if width == 1440:
                    linked = page.locator("a[href^='/']").evaluate_all("(links) => links.map(a => a.getAttribute('href'))")
                    paths.update(link.split("#")[0] for link in linked if "#" not in link)
            print(f"Checked six pages at {width} x {height}")
        load(page, "/catalog")
        expect(page.locator("[data-filter-panel]")).not_to_have_attribute("open", "")
        page.locator("[data-filter-panel] summary").click()
        expect(page.locator("#source")).to_be_visible()
        page.locator("[data-filter-panel] summary").click()
        page.get_by_role("button", name="Меню").click()
        expect(page.get_by_role("navigation", name="Основная навигация")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.get_by_role("navigation", name="Основная навигация")).to_be_hidden()
        screenshot(page, "mobile", full_page=False)

        page.route("**/*", lambda route: route.abort() if route.request.resource_type == "image"
                   and not route.request.url.startswith(BASE_URL) else route.continue_())
        load(page, "/")
        expect(page.locator(".hero-cover").first.locator(".cover-title")).to_be_visible()
        expect(page.locator(".hero-cover .has-image")).to_have_count(0)
        load(page, "/favorites")
        page.evaluate("localStorage.setItem('librarium.favorite-editions', '[2147483647]')")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("[data-favorites-error]")).to_contain_text("Недоступных изданий")
        verify_links(page, paths)
        assert not errors, errors
        print(f"Browser scenarios passed, {len(paths)} internal URLs checked, no JavaScript errors.")
        browser.close()


if __name__ == "__main__":
    main()

