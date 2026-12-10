# Демонстрация дедупликации

## Издания, подтверждённые в двух каталогах

| Издание | Год | Общий ISBN‑13 | Что видно при сверке | Каталоги |
|---|---:|---|---|---|
| *The Dream and the Grace* | 2001 | 9780715207772 | У Джеймса А. Уайта совпадают автор, год и ISBN. В названиях издателя различие `Saint` и `St`. | [Google Books](https://books.google.com/books?id=B3ROOAAACAAJ) · [Internet Archive](https://archive.org/details/dreamgrace0000jame) |
| *From Faith to Reason* | 2011 | 9781607461906 | Internet Archive добавляет подзаголовок. Автор Брайан Бейкер, год и ISBN совпадают. | [Google Books](https://books.google.com/books?id=BNyipwAACAAJ) · [Internet Archive](https://archive.org/details/isbn_9781607461906) |
| *Yet, Home* | 2016 | 9781365522413 | Имя `NOOR, IRENE` соответствует `Irene Noor`. ISBN‑10 `1365522415` и ISBN‑13 `9781365522413` дают один проверенный ключ. | [Google Books](https://books.google.com/books?id=6tXkDQAAQBAJ) · [Internet Archive](https://archive.org/details/yethome0000noor) |
| *Un soupçon d’interdit* | 2010 | 9782714446022 | Французский язык обозначен `fr` и `fre`. В карточке архива имя Франсуазы Бурден записано с фамилией впереди и годом рождения. | [Google Books](https://books.google.com/books?id=yhOpcQAACAAJ) · [Internet Archive](https://archive.org/details/unsoupondinterdi0000bour) |

У каждой пары две исходные записи с разными ID и общим `book_id`. В `raw_data` видны исходные ISBN и написания полей. [Все примеры и ссылки](../data/reports/database_audit.json)

## Когда объединять нельзя

- *Manon Lescaut* — произведение совпадает, библиографические свидетельства относятся к англоязычной публикации 1959 года и электронной версии 1996 года. [Internet Archive](https://archive.org/metadata/manonlescaut0000unse_r5j5) · [Project Gutenberg](https://www.gutenberg.org/ebooks/468)
- *Paradise Lost* — одна электронная публикация содержит 10 книг, вторая 12. Разницу подтверждают заметки каталога. [Gutenberg № 20](https://www.gutenberg.org/ebooks/20) · [Gutenberg № 26](https://www.gutenberg.org/ebooks/26)
- *Navigating the Academic Career* — у архивной карточки есть ISBN нескольких форматов. Одного пересекающегося номера недостаточно, чтобы определить формат оцифрованного экземпляра. [Internet Archive](https://archive.org/metadata/navigatingacadem0000shaw) · [Open Library](https://openlibrary.org/books/OL30661761M)

## Запросы для показа результата

```sql
SELECT b.id, b.title, b.isbns::text AS isbn13,
       count(DISTINCT s.code) AS catalog_count,
       string_agg(s.code || ' · ' || sr.external_id, ', ' ORDER BY s.code) AS records
FROM catalog_books b
JOIN source_records sr ON sr.book_id = b.id
JOIN sources s ON s.id = sr.source_id
GROUP BY b.id, b.title, b.isbns::text
HAVING count(DISTINCT s.code) > 1
ORDER BY b.title;
```

```sql
SELECT b.id, s.code, sr.external_id,
       sr.raw_data->>'title' AS source_title, b.published_year, sr.source_url
FROM catalog_books b
JOIN source_records sr ON sr.book_id = b.id
JOIN sources s ON s.id = sr.source_id
WHERE b.normalized_title IN ('manon lescaut', 'paradise lost')
ORDER BY b.normalized_title, b.id, s.code;
```
