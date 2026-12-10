# ER-диаграмма каталога книг

[Открыть графическую диаграмму SVG](ER.svg)

```mermaid
erDiagram
    sources ||--o{ source_records : "публикует"
    books ||--o{ source_records : "представлена в"
    books ||--o{ book_authors : "имеет"
    authors ||--o{ book_authors : "участвует"

    sources {
        integer id PK
        varchar code UK
        varchar name
    }
    books {
        integer id PK
        varchar dedup_key UK
        text title
        text normalized_title
        text publisher
        varchar published_date
        integer published_year
        text description
        integer page_count
        varchar language
        json isbns
        json categories
        text url
        text image_url
        varchar catalog_issue
    }
    authors {
        integer id PK
        varchar normalized_name UK
        varchar name
    }
    book_authors {
        integer book_id PK, FK
        integer author_id PK, FK
        integer position
    }
    source_records {
        integer id PK
        integer source_id FK
        integer book_id FK
        varchar external_id
        text source_url
        numeric price
        varchar price_currency
        timestamptz collected_at
        json raw_data
    }
```

Для каждой записи каталога обязательны источник и книга. Пара `(source_id, external_id)` уникальна и идентифицирует запись внутри источника. Таблица `book_authors` реализует связь многие-ко-многим с составным первичным ключом и порядком авторов. В `source_records.raw_data` сохраняются исходные метаданные и источник каждого значения.

Индексы поддерживают поиск по нормализованному названию, получение записей по книге и получение книг по автору. PostgreSQL создаёт индексы для первичных ключей и ограничений уникальности. Ограничения на цену и валюту проверяют неотрицательное число и трёхбуквенный код. Цена, валюта и время сбора допускают `NULL` при отсутствии исходного значения.

## Нормализация

Базовые сущности разделены по зависимостям. Название источника зависит от его кода и хранится в `sources`. Ссылка, цена, время сбора и исходный JSON зависят от отдельной карточки и хранятся в `source_records`. Канонические библиографические сведения относятся к изданию и хранятся в `books`. Имя автора зависит от его записи в `authors`, а позиция автора в книге зависит от пары `(book_id, author_id)`. Поэтому изменение цены в каталоге не требует изменений в карточке книги. Одна карточка может принадлежать только одному изданию.

JSON для `raw_data` сохраняет неоднородный ответ источника. Массивы `isbns` и `categories` — осознанное упрощение реляционной модели для двух списочных атрибутов. Общие жанровые справочники и связи ISBN вынесены за текущий объём проекта. Строгая первая нормальная форма для их отдельных элементов потребовала бы дочерних таблиц. Основные идентификаторы, реквизиты карточек и связи между сущностями реляционные.

Представление `catalog_books` показывает издания без признака `catalog_issue`. Подтверждённые некнижные материалы и записи с неизвестным названием остаются в таблице `books` и доступны для аудита по исходным связям. Изображения хранятся как ссылки. Индекс названия обслуживает точные сравнения по нормализованному названию. Для полнотекстового поиска по названию и описанию индекс будет зависеть от реализации этапа 4.
