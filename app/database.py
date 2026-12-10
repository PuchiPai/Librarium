"""Общие настройки подключения приложения и скриптов импорта."""

import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, URL


ROOT_DIR = Path(__file__).resolve().parents[1]


def create_database_engine() -> Engine:
    load_dotenv(ROOT_DIR / ".env")
    password = os.getenv("DB_PASSWORD")
    if not password:
        raise ValueError("В настройках отсутствует DB_PASSWORD.")

    port = int(os.getenv("DB_PORT", "5432"))
    timeout = int(os.getenv("DB_CONNECT_TIMEOUT", "5"))
    if not 1 <= port <= 65535 or not 1 <= timeout <= 60:
        raise ValueError("Недопустимый порт или таймаут подключения к PostgreSQL.")

    url = URL.create(
        "postgresql+psycopg",
        username=os.getenv("DB_USER", "books_user"),
        password=password,
        host=os.getenv("DB_HOST", "localhost"),
        port=port,
        database=os.getenv("DB_NAME", "books_integration"),
    )
    return create_engine(
        url,
        connect_args={"connect_timeout": timeout},
        hide_parameters=True,
        pool_pre_ping=True,
        pool_timeout=timeout,
    )
