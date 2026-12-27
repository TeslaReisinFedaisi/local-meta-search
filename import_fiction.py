#!/usr/bin/env python3
"""
LibGen Fiction MySQL Dump -> Mevcut SQLite (books.db) Streaming Aktarıcı

`fiction.sql` (MySQL dump) dosyasını RAM'e yüklemeden satır satır okur,
`fiction` tablosundaki Title, Author, Year, Language, Extension, Filesize ve MD5
sütunlarını `source = 'libgen_fiction'` etiketiyle mevcut `books.db` veritabanına
ekler (mevcut `libgen_nonfiction` kayıtlarını koruyarak) ve FTS5 indeksini günceller.

Kullanım:
    python import_fiction.py
    python import_fiction.py --input data/fiction.sql --db books.db
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from import_libgen import (
    COLUMN_DEF_RE,
    CREATE_TABLE_RE,
    INSERT_PREFIX_RE,
    format_filesize,
    iter_mysql_tuples,
    map_column_indices,
    print_progress,
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_DB_PATH = BASE_DIR / "books.db"
SOURCE_LABEL = "libgen_fiction"

# Standart LibGen `fiction` tablosu için yedek sütun indeksleri
# (CREATE TABLE başlığı veya explicit kolon listesi bulunamazsa kullanılır)
FICTION_FALLBACK_INDICES: Dict[str, int] = {
    "id": 0,
    "md5": 1,
    "title": 2,
    "author": 3,
    "language": 6,
    "year": 7,
    "extension": 14,
    "filesize": 15,
}


def find_default_fiction_sql() -> Path:
    """data/ klasöründe fiction.sql veya *fiction*.sql dosyasını bulur."""
    exact = DATA_DIR / "fiction.sql"
    if exact.exists():
        return exact
    if DATA_DIR.exists():
        candidates = sorted(DATA_DIR.glob("*fiction*.sql"))
        if candidates:
            return candidates[0]
    return exact


def ensure_books_schema(conn: sqlite3.Connection) -> None:
    """
    books tablosunun varlığını ve `source` sütununu doğrular.
    Mevcut kayıtları silmeden ALTER TABLE ile `source` sütununu ekler.
    """
    tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='books'"
    ).fetchone()
    if not tbl:
        conn.execute(
            """
            CREATE TABLE books (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                author TEXT NOT NULL,
                year TEXT NOT NULL,
                language TEXT NOT NULL,
                extension TEXT NOT NULL,
                filesize TEXT NOT NULL,
                md5 TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'libgen_nonfiction'
            );
            """
        )
        conn.commit()
        return

    cols = {row[1].lower() for row in conn.execute("PRAGMA table_info(books)").fetchall()}
    if "source" not in cols:
        print("[*] Mevcut books tablosuna 'source' sütunu ekleniyor (ALTER TABLE)...")
        conn.execute(
            "ALTER TABLE books ADD COLUMN source TEXT NOT NULL DEFAULT 'libgen_nonfiction';"
        )
        conn.commit()
        print("[+] 'source' sütunu eklendi (mevcut kayıtlar 'libgen_nonfiction' olarak korundu).")


def extract_fiction_row(
    fields: List[str],
    col_map: Dict[str, int],
) -> Optional[Tuple[str, str, str, str, str, str, str, str]]:
    """Fiction satırından (title, author, year, language, extension, filesize, md5, source) ayıklar."""
    # Yalnızca ihtiyacımız olan alanların (id hariç) maksimum indeksini kontrol et
    needed_indices = [idx for key, idx in col_map.items() if key != "id"]
    if not needed_indices or len(fields) <= max(needed_indices):
        return None

    def get_val(key: str) -> str:
        idx = col_map.get(key)
        if idx is None or idx >= len(fields):
            return ""
        return fields[idx].strip()

    title = get_val("title")
    md5 = get_val("md5").lower()
    if not title:
        return None
    if md5 and len(md5) > 32:
        md5 = md5[:32]

    author = get_val("author") or "Bilinmeyen Yazar"
    year = get_val("year")
    language = get_val("language") or "Bilinmiyor"
    extension = get_val("extension").lower().lstrip(".") or "unknown"
    filesize = format_filesize(get_val("filesize"))

    return (title, author, year, language, extension, filesize, md5, SOURCE_LABEL)


def import_fiction_sql(
    sql_path: Path,
    db_path: Path,
    batch_size: int = 50_000,
    target_table: str = "fiction",
) -> None:
    """Fiction MySQL dump dosyasını satır satır okuyarak mevcut books.db içine ekler."""
    if not sql_path.exists():
        print(f"[HATA] Fiction SQL dosyası bulunamadı: {sql_path}", file=sys.stderr)
        sys.exit(1)

    file_size_str = format_filesize(str(sql_path.stat().st_size))
    print(f"[*] Kaynak dosya: {sql_path} ({file_size_str})")
    print(f"[*] Hedef veritabanı: {db_path}")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)

    try:
        ensure_books_schema(conn)

        existing_nonfiction = conn.execute(
            "SELECT COUNT(*) FROM books WHERE source = 'libgen_nonfiction'"
        ).fetchone()[0]
        existing_fiction = conn.execute(
            "SELECT COUNT(*) FROM books WHERE source = ?", (SOURCE_LABEL,)
        ).fetchone()[0]
        print(
            f"[*] Mevcut kayıtlar -> libgen_nonfiction: {existing_nonfiction:,} | "
            f"libgen_fiction: {existing_fiction:,}"
        )

        # Toplu yazma için hızlandırma (işlem sonunda güvenli moda geri alınır)
        conn.execute("PRAGMA synchronous = OFF;")
        conn.execute("PRAGMA journal_mode = MEMORY;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        conn.execute("PRAGMA cache_size = -128000;")

        if existing_fiction > 0:
            print(f"[*] Eski {existing_fiction:,} libgen_fiction kaydı temizleniyor...")
            conn.execute("DELETE FROM books WHERE source = ?", (SOURCE_LABEL,))
            conn.commit()

        # Toplu ekleme sırasında ikincil indeksleri geçici kaldır (sonunda hızla yeniden kurulur)
        print("[*] Toplu aktarım için ikincil indeksler geçici olarak kaldırılıyor...")
        for idx_name in (
            "idx_books_extension",
            "idx_books_language",
            "idx_books_md5",
            "idx_books_source",
        ):
            conn.execute(f"DROP INDEX IF EXISTS {idx_name};")
        conn.commit()

        insert_sql = (
            "INSERT INTO books "
            "(title, author, year, language, extension, filesize, md5, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        )
        cursor = conn.cursor()

        table_schemas: Dict[str, Optional[Dict[str, int]]] = {}
        current_create_table: Optional[str] = None
        current_create_cols: List[str] = []

        active_insert_table: Optional[str] = None
        active_col_map: Optional[Dict[str, int]] = None

        batch: List[Tuple[str, str, str, str, str, str, str, str]] = []
        lines_read = 0
        rows_inserted = 0
        start_time = time.perf_counter()
        last_print = start_time
        target_lower = target_table.lower()

        print("[*] Streaming okuma başlatılıyor (düşük RAM modu)...")
        with open(sql_path, "r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                lines_read += 1
                stripped = raw_line.strip()

                if not stripped or stripped.startswith("--") or stripped.startswith("/*"):
                    continue

                # CREATE TABLE bloklarından sütun sıralamasını öğren
                if current_create_table is not None:
                    if stripped.startswith(")"):
                        col_map = map_column_indices(current_create_cols)
                        table_schemas[current_create_table.lower()] = col_map
                        current_create_table = None
                        current_create_cols = []
                    else:
                        col_match = COLUMN_DEF_RE.match(raw_line)
                        if col_match:
                            current_create_cols.append(col_match.group(1))
                    continue

                create_match = CREATE_TABLE_RE.match(raw_line)
                if create_match:
                    current_create_table = create_match.group(1)
                    current_create_cols = []
                    continue

                values_payload: Optional[str] = None
                insert_match = INSERT_PREFIX_RE.match(raw_line)
                if insert_match:
                    tbl_name = insert_match.group(1).lower()
                    if tbl_name != target_lower:
                        active_insert_table = None
                        active_col_map = None
                        continue

                    explicit_cols = insert_match.group(2)
                    col_map = None
                    if explicit_cols:
                        col_names = [c.strip().strip("`") for c in explicit_cols.split(",")]
                        col_map = map_column_indices(col_names)
                    elif tbl_name in table_schemas:
                        col_map = table_schemas[tbl_name]
                    else:
                        col_map = FICTION_FALLBACK_INDICES

                    if col_map is None:
                        active_insert_table = None
                        active_col_map = None
                        continue

                    active_insert_table = tbl_name
                    active_col_map = col_map
                    values_payload = raw_line[insert_match.end():]
                elif active_insert_table is not None and active_col_map is not None:
                    values_payload = raw_line

                if values_payload and active_col_map is not None:
                    for fields in iter_mysql_tuples(values_payload):
                        row = extract_fiction_row(fields, active_col_map)
                        if row is not None:
                            batch.append(row)

                        if len(batch) >= batch_size:
                            cursor.executemany(insert_sql, batch)
                            conn.commit()
                            rows_inserted += len(batch)
                            batch.clear()

                            now = time.perf_counter()
                            if now - last_print >= 0.25:
                                print_progress(lines_read, rows_inserted, start_time)
                                last_print = now

                    if stripped.endswith(";"):
                        active_insert_table = None
                        active_col_map = None

        if batch:
            cursor.executemany(insert_sql, batch)
            conn.commit()
            rows_inserted += len(batch)
            batch.clear()

        print_progress(lines_read, rows_inserted, start_time, final=True)

        print("\n[*] İndeksler yeniden oluşturuluyor...")
        t_idx = time.perf_counter()
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_extension ON books(extension);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_language ON books(language COLLATE NOCASE);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_md5 ON books(md5);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_source ON books(source);")
        conn.commit()
        print(f"[+] İndeksler {time.perf_counter() - t_idx:.2f} saniyede oluşturuldu.")

        print("[*] FTS5 tam metin arama tablosu tüm kayıtları kapsayacak şekilde güncelleniyor...")
        t_fts = time.perf_counter()
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
                title,
                author,
                content='books',
                content_rowid='id',
                tokenize='unicode61 remove_diacritics 2'
            );
            """
        )
        conn.execute("INSERT INTO books_fts(books_fts) VALUES('rebuild');")
        conn.commit()
        print(f"[+] FTS5 indeksi {time.perf_counter() - t_fts:.2f} saniyede güncellendi.")

        conn.execute("PRAGMA journal_mode = DELETE;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("PRAGMA optimize;")
        conn.commit()

        total_after = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        db_size_str = format_filesize(str(db_path.stat().st_size))
        print(f"[+] İşlem tamamlandı! Eklenen LibGen Fiction kaydı: {rows_inserted:,}")
        print(f"[+] Veritabanındaki toplam kitap sayısı: {total_after:,} ({db_size_str})")
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="LibGen Fiction MySQL dump -> mevcut books.db streaming aktarıcı"
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Kaynak fiction SQL dosyası yolu (varsayılan: data/fiction.sql veya data/*fiction*.sql)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Hedef SQLite veritabanı yolu (varsayılan: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50_000,
        help="Toplu yazma (commit) boyutu (varsayılan: 50000)",
    )
    parser.add_argument(
        "--table",
        type=str,
        default="fiction",
        help="Aktarılacak MySQL tablo adı (varsayılan: fiction)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    sql_path = args.input if args.input is not None else find_default_fiction_sql()
    import_fiction_sql(
        sql_path=sql_path,
        db_path=args.db,
        batch_size=max(100, args.batch_size),
        target_table=args.table,
    )


if __name__ == "__main__":
    main()
