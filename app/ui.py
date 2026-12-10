"""Подготовка контекста страниц Librarium."""

from datetime import date
from decimal import Decimal
import re
from urllib.parse import urlencode, urlsplit, urlunsplit

from fastapi import Request
from fastapi.templating import Jinja2Templates

from .catalog import CATALOG_LANGUAGE_ALIASES
from .database import ROOT_DIR
from .schemas import BookFilters

SOURCE_INFO = {
    "google_books": ("Google Books", "Каталог печатных и электронных изданий с библиографией и превью.", "https://books.google.com/"),
    "internet_archive": ("Internet Archive", "Цифровой архив с каталогом оцифрованных книг и библиотечных коллекций.", "https://archive.org/details/texts"),
    "gutenberg": ("Project Gutenberg", "Библиотека бесплатных электронных книг, прежде всего произведений общественного достояния.", "https://www.gutenberg.org/"),
}
LANGUAGES = {
    "en": "Английский", "fr": "Французский", "de": "Немецкий", "ru": "Русский",
    "ja": "Японский", "zh": "Китайский", "it": "Итальянский", "es": "Испанский",
    "la": "Латинский", "pt": "Португальский", "nl": "Нидерландский", "el": "Греческий",
    "sv": "Шведский", "pl": "Польский", "fi": "Финский", "da": "Датский",
}


def safe_url(value, image=False):
    if not value or any(char.isspace() or char == "\\" for char in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
            return None
    except ValueError:
        return None
    if image and url.scheme == "http" and (
        url.hostname in ("archive.org", "www.gutenberg.org", "gutenberg.org", "books.google.com")
        or url.hostname.endswith(".googleusercontent.com")
    ):
        return urlunsplit(url._replace(scheme="https"))
    return value


def number(value):
    return f"{value:,}".replace(",", " ")


def money(price, currency):
    text = f"{Decimal(price):,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00")
    return f"{text} {currency}"


def catalog_url(filters: BookFilters, page=1, drop=None):
    query = filters.model_dump(exclude_unset=True, exclude_none=True, exclude={"page"})
    if drop:
        query.pop(drop, None)
    if page > 1:
        query["page"] = page
    return "/catalog" + ("?" + urlencode(query) if query else "")


def language_label(value):
    if not value:
        return None
    labels = []
    for language in re.split(r"[,;]", value):
        language = language.strip()
        code = language.lower().split("-", 1)[0]
        labels.append(LANGUAGES.get(CATALOG_LANGUAGE_ALIASES.get(code, code), language))
    return ", ".join(dict.fromkeys(labels))


def publication_date(value):
    if isinstance(value, str) and len(value) >= 10 and (len(value) == 10 or value[10] == "T"):
        try:
            return date.fromisoformat(value[:10]).strftime("%d.%m.%Y")
        except ValueError:
            return value
    return value


templates = Jinja2Templates(directory=ROOT_DIR / "app" / "templates")
templates.env.filters.update(number=number, money=money, safe_url=safe_url,
                             language_label=language_label, publication_date=publication_date)
templates.env.globals.update(source_info=SOURCE_INFO, languages=LANGUAGES, catalog_url=catalog_url)


def render(request: Request, name: str, section="", status=200, **context):
    return templates.TemplateResponse(
        request=request, name=name, context={"section": section, **context}, status_code=status
    )


def percent(value, total):
    return round(100 * value / total, 1) if total else 0
