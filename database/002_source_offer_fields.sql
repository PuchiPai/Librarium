BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.source_records
    ADD COLUMN IF NOT EXISTS price numeric CHECK (price >= 0),
    ADD COLUMN IF NOT EXISTS price_currency varchar(3) CHECK (price_currency ~ '^[A-Z]{3}$'),
    ADD COLUMN IF NOT EXISTS collected_at timestamptz;

-- Старые даты неизвестны. Восстанавливаем только цены с валютой из исходного JSON.
UPDATE public.source_records
SET price = (raw_data->>'price')::numeric,
    price_currency = raw_data->>'price_currency'
WHERE price IS NULL AND price_currency IS NULL
    AND json_typeof(raw_data->'price') = 'number'
    AND raw_data->>'price' ~ '^[0-9]+([.][0-9]+)?$'
    AND raw_data->>'price_currency' ~ '^[A-Z]{3}$';

COMMIT;
