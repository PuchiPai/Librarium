"""HTTP API интеграционного каталога."""

import logging
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy.engine import Connection
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError, TimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import catalog
from .database import ROOT_DIR, create_database_engine
from .schemas import BookDetail, BookFilters, BookPage, CatalogStats, HealthStatus, SearchFilters, SourceInfo
from .ui import percent, render


logger = logging.getLogger(__name__)
app_dir = ROOT_DIR / "app"


class DatabaseUnavailable(Exception):
    """Запрос не смог получить рабочее подключение к PostgreSQL."""


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        engine = create_database_engine()
    except ValueError:
        logger.warning("Некорректные настройки подключения к PostgreSQL.")
        engine = None

    app.state.engine = engine
    try:
        yield
    finally:
        if engine is not None:
            engine.dispose()


app = FastAPI(
    title="Интеграционный каталог книг",
    description="Поиск и просмотр изданий, собранных из Google Books, Internet Archive и Project Gutenberg.",
    version="1.0.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=app_dir / "static"), name="static")


def get_connection(request: Request) -> Iterator[Connection]:
    engine = request.app.state.engine
    if engine is None:
        raise DatabaseUnavailable
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield connection
    except (OperationalError, InterfaceError, TimeoutError) as error:
        logger.warning("Подключение к PostgreSQL недоступно (%s).", type(error).__name__)
        raise DatabaseUnavailable from None


Database = Annotated[Connection, Depends(get_connection)]
BookId = Annotated[int, Path(ge=1, le=2_147_483_647, description="ID издания в каталоге")]


@app.exception_handler(DatabaseUnavailable)
async def database_unavailable(request: Request, error: DatabaseUnavailable):
    if request.url.path == "/health":
        return JSONResponse(status_code=503, content={"status": "unavailable", "database": "unavailable"})
    if is_html(request):
        return render(request, "error.html", status=503, code=503, heading="Каталог временно недоступен",
                      message="Не удалось подключиться к базе данных. Попробуйте снова чуть позже.")
    return JSONResponse(status_code=503, content={"detail": "База данных временно недоступна."})


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, error: SQLAlchemyError):
    logger.error("Ошибка запроса к PostgreSQL (%s).", type(error).__name__)
    if is_html(request):
        return render(request, "error.html", status=500, code=500, heading="Не удалось загрузить страницу",
                      message="Попробуйте обновить страницу или вернуться в каталог.")
    return JSONResponse(status_code=500, content={"detail": "Не удалось выполнить запрос к каталогу."})


def is_html(request):
    path = request.url.path
    return not path.startswith(("/api/", "/product/", "/docs", "/static/")) and path not in (
        "/search", "/health", "/openapi.json", "/redoc",
    )


@app.exception_handler(StarletteHTTPException)
async def page_error(request, error):
    if is_html(request) and error.status_code == 404:
        return render(request, "error.html", status=404, code=404, heading="Страница не найдена",
                      message="Возможно, ссылка устарела. Попробуйте найти нужное издание в каталоге.")
    return await http_exception_handler(request, error)


@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    if is_html(request):
        return render(request, "error.html", status=422, code=422, heading="Некорректный адрес или параметры",
                      message="Вернитесь в каталог и задайте параметры ещё раз.")
    return await request_validation_exception_handler(request, error)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request, connection: Database):
    stats = catalog.get_stats(connection)
    return render(request, "index.html", "home", stats=stats, featured=catalog.showcase(connection))


@app.get("/catalog", response_class=HTMLResponse, include_in_schema=False)
def catalog_page(request: Request, connection: Database):
    try:
        filters = BookFilters.model_validate({key: value for key, value in request.query_params.items() if value.strip()})
    except ValidationError as error:
        raise RequestValidationError(error.errors()) from None
    result = catalog.list_books(connection, filters)
    first = max(1, min(filters.page - 2, result["total_pages"] - 4))
    last = min(result["total_pages"], first + 4)
    return render(request, "catalog.html", "catalog", filters=filters, result=result,
                  options=catalog.filter_options(connection), pages=range(first, last + 1))


@app.get("/books/{id}", response_class=HTMLResponse, include_in_schema=False)
def edition_page(request: Request, id: BookId, connection: Database):
    book = catalog.get_book(connection, id)
    if book is None:
        return render(request, "error.html", "catalog", status=404, code=404, heading="Издание не найдено",
                      message="Эта карточка недоступна в каталоге. Воспользуйтесь поиском, чтобы найти другое издание.")
    return render(request, "book_detail.html", "catalog", book=book)


@app.get("/favorites", response_class=HTMLResponse, include_in_schema=False)
def favorites_page(request: Request):
    return render(request, "favorites.html", "favorites")


@app.get("/statistics", response_class=HTMLResponse, include_in_schema=False)
def statistics_page(request: Request, connection: Database):
    return render(request, "statistics.html", "statistics", stats=catalog.get_stats(connection),
                  examples=catalog.showcase(connection, shared=True), completeness=catalog.source_completeness(connection),
                  percent=percent)


@app.get("/about", response_class=HTMLResponse, include_in_schema=False)
def about_page(request: Request):
    return render(request, "about.html", "about")


@app.get("/about/schema.svg", include_in_schema=False)
def schema_image():
    return FileResponse(ROOT_DIR / "database" / "ER.svg", media_type="image/svg+xml")


@app.get("/search", response_model=BookPage, summary="Поиск изданий", tags=["Каталог"])
def search(filters: Annotated[SearchFilters, Query()], connection: Database):
    return catalog.list_books(connection, filters)


@app.get("/api/books", response_model=BookPage, summary="Каталог изданий", tags=["Каталог"])
def books(filters: Annotated[BookFilters, Query()], connection: Database):
    return catalog.list_books(connection, filters)


@app.get("/product/{id}", response_model=BookDetail, summary="Карточка издания", tags=["Каталог"],
         responses={404: {"description": "Издание отсутствует в витрине"}})
@app.get("/api/books/{id}", response_model=BookDetail, summary="Подробности издания", tags=["Каталог"],
         responses={404: {"description": "Издание отсутствует в витрине"}})
def book_detail(id: BookId, connection: Database):
    book = catalog.get_book(connection, id)
    if book is None:
        raise HTTPException(status_code=404, detail="Издание не найдено.")
    return book


@app.get("/api/sources", response_model=list[SourceInfo], summary="Источники каталога", tags=["Статистика"])
def sources(connection: Database):
    return catalog.list_sources(connection)


@app.get("/api/stats", response_model=CatalogStats, summary="Статистика базы данных", tags=["Статистика"])
def stats(connection: Database):
    return catalog.get_stats(connection)


@app.get("/health", response_model=HealthStatus, summary="Проверка подключения к PostgreSQL", tags=["Служебное"],
         responses={503: {"model": HealthStatus, "description": "PostgreSQL недоступна"}})
def health(connection: Database):
    connection.exec_driver_sql("SELECT 1")
    return {"status": "ok", "database": "ok"}
