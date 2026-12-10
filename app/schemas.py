"""Контракты API для каталога и будущего веб-интерфейса."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints


SearchText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
SourceCode = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-zA-Z0-9_]{1,50}$")]
Language = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-zA-Z][a-zA-Z0-9-]{0,24}$")]
Currency = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-zA-Z]{3}$")]


class BookFilters(BaseModel):
    q: SearchText | None = Field(default=None, description="Название, описание, автор или полный ISBN")
    source: SourceCode | None = Field(default=None, description="Код каталога-источника")
    language: Language | None = Field(default=None, description="Язык, например en, eng, fr")
    year: int | None = Field(default=None, ge=1, le=9999, description="Год издания")
    sort: Literal["title", "year", "price"] = "title"
    order: Literal["asc", "desc"] = "asc"
    currency: Currency | None = Field(default=None, description="Валюта расчёта минимальной цены")
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=20, ge=1, le=100)


class SearchFilters(BookFilters):
    q: SearchText = Field(description="Название, описание, автор или полный ISBN")


class BookItem(BaseModel):
    id: int
    title: str
    authors: list[str]
    description: str | None
    isbns: list[str]
    categories: list[str]
    publisher: str | None
    published_date: str | None
    published_year: int | None
    language: str | None
    page_count: int | None
    image_url: str | None
    url: str | None
    min_price: Decimal | None
    price_currency: str | None
    prices_by_currency: dict[str, Decimal]
    source_names: list[str] = Field(default_factory=list)


class SourceOffer(BaseModel):
    source_id: int
    source_code: str
    source_name: str
    external_id: str
    url: str | None
    price: Decimal | None
    currency: str | None
    collected_at: datetime | None
    source_title: str | None = None


class BookDetail(BookItem):
    offers: list[SourceOffer]


class BookPage(BaseModel):
    items: list[BookItem]
    total: int
    page: int
    page_size: int
    total_pages: int


class SourceInfo(BaseModel):
    id: int
    code: str
    name: str
    records: int
    catalog_editions: int


class Completeness(BaseModel):
    description: int
    isbns: int
    image_url: int
    authors: int
    categories: int
    publisher: int
    published_date: int
    published_year: int
    page_count: int
    language: int
    price: int


class CatalogStats(BaseModel):
    source_records: int
    editions: int
    catalog_editions: int
    authors: int
    author_links: int
    source_count: int
    multi_source_editions: int
    sources: list[SourceInfo]
    completeness: Completeness


class HealthStatus(BaseModel):
    status: Literal["ok", "unavailable"]
    database: Literal["ok", "unavailable"]
