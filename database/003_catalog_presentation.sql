BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.books
    ADD COLUMN IF NOT EXISTS image_url text,
    ADD COLUMN IF NOT EXISTS catalog_issue varchar(32)
        CHECK (catalog_issue IN ('unknown_title', 'not_a_book'));

CREATE OR REPLACE VIEW public.catalog_books AS
SELECT * FROM public.books WHERE catalog_issue IS NULL;

COMMIT;
