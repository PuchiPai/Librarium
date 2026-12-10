
from sqlalchemy import text

from load_database import create_database_engine


def test_database():
    """Проверяет подключение к PostgreSQL."""

    engine = create_database_engine()

    try:
        # Проверяем подключение.
        with engine.connect() as connection:
            result = connection.execute(
                text("SELECT version(), current_database(), current_user")
            )

            row = result.fetchone()

            print("=" * 60)
            print("ПОДКЛЮЧЕНИЕ К POSTGRESQL УСПЕШНО")
            print("=" * 60)

            print(f"\nВерсия PostgreSQL:\n{row[0]}")
            print(f"\nБаза данных: {row[1]}")
            print(f"Пользователь: {row[2]}")

            print("\nВсе настройки работают правильно!")

    finally:
        engine.dispose()


if __name__ == "__main__":
    test_database()
