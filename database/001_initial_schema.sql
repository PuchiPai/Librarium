BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.sources (
    id serial PRIMARY KEY,
    code varchar(50) NOT NULL UNIQUE,
    name varchar(150) NOT NULL
);

CREATE TABLE IF NOT EXISTS public.books (
    id serial PRIMARY KEY,
    dedup_key varchar(700) NOT NULL UNIQUE,
    title text NOT NULL,
    normalized_title text NOT NULL,
    publisher text,
    published_date varchar(100),
    published_year integer,
    description text,
    page_count integer,
    language varchar(50),
    isbns json NOT NULL,
    categories json NOT NULL,
    url text
);

CREATE TABLE IF NOT EXISTS public.authors (
    id serial PRIMARY KEY,
    name varchar(500) NOT NULL,
    normalized_name varchar(700) NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS public.book_authors (
    book_id integer NOT NULL REFERENCES public.books(id) ON DELETE CASCADE,
    author_id integer NOT NULL REFERENCES public.authors(id) ON DELETE CASCADE,
    position integer NOT NULL,
    PRIMARY KEY (book_id, author_id)
);

CREATE TABLE IF NOT EXISTS public.source_records (
    id serial PRIMARY KEY,
    book_id integer NOT NULL REFERENCES public.books(id) ON DELETE CASCADE,
    source_id integer NOT NULL REFERENCES public.sources(id) ON DELETE CASCADE,
    external_id varchar(300) NOT NULL,
    source_url text,
    raw_data json NOT NULL,
    CONSTRAINT uq_source_external_id UNIQUE (source_id, external_id)
);

CREATE INDEX IF NOT EXISTS ix_books_normalized_title ON public.books (normalized_title);
CREATE INDEX IF NOT EXISTS ix_source_records_book_id ON public.source_records (book_id);
CREATE INDEX IF NOT EXISTS ix_book_authors_author_id ON public.book_authors (author_id);

COMMIT;
