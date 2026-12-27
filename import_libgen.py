#!/usr/bin/env python3
"""
LibGen MySQL Dump -> SQLite + FTS5 Dönüştürücü (Streaming)

Büyük boyutlu `libgen_compact.sql` dosyalarını RAM'e tek seferde yüklemeden
satır satır (streaming) okur, yalnızca gerekli metadata alanlarını ayıklar
ve hızlı tam metin araması (FTS5) destekli `books.db` veritabanını oluşturur.

Kullanım:
    python import_libgen.py --sample
    python import_libgen.py
    python import_libgen.py --input data/libgen_compact.sql --db books.db
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SQL_PATH = BASE_DIR / "data" / "libgen_compact.sql"
DEFAULT_DB_PATH = BASE_DIR / "books.db"

# Standart LibGen `updated` / `updated_edited` tablosundaki sütun indeksleri
# (CREATE TABLE başlığı bulunamazsa yedek olarak kullanılır)
LIBGEN_DEFAULT_INDICES: Dict[str, int] = {
    "id": 0,
    "title": 1,
    "author": 5,
    "year": 6,
    "language": 12,
    "filesize": 35,
    "extension": 36,
    "md5": 37,
}

# 8 sütunlu kompakt şema yedeği (id, title, author, year, language, extension, filesize, md5)
COMPACT_8_INDICES: Dict[str, int] = {
    "id": 0,
    "title": 1,
    "author": 2,
    "year": 3,
    "language": 4,
    "extension": 5,
    "filesize": 6,
    "md5": 7,
}

COLUMN_ALIASES: Dict[str, Tuple[str, ...]] = {
    "id": ("id", "book_id"),
    "title": ("title",),
    "author": ("author", "authors"),
    "year": ("year",),
    "language": ("language", "lang"),
    "extension": ("extension", "ext", "format"),
    "filesize": ("filesize", "size", "file_size"),
    "md5": ("md5", "md5hash"),
}

CREATE_TABLE_RE = re.compile(
    r"^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?([A-Za-z0-9_]+)`?",
    re.IGNORECASE,
)
COLUMN_DEF_RE = re.compile(r"^\s*`([A-Za-z0-9_]+)`\s+", re.IGNORECASE)
INSERT_PREFIX_RE = re.compile(
    r"^\s*INSERT\s+(?:IGNORE\s+)?INTO\s+`?([A-Za-z0-9_]+)`?\s*"
    r"(?:\(([^)]+)\)\s*)?VALUES\s*",
    re.IGNORECASE,
)

UNESCAPE_MAP = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "0": "\0",
    "b": "\b",
    "Z": "\x1a",
    "'": "'",
    '"': '"',
    "\\": "\\",
}


def format_filesize(raw_value: str) -> str:
    """Bayt cinsinden dosya boyutunu okunabilir formata çevirir (örn: 4.2 MB)."""
    text = (raw_value or "").strip()
    if not text:
        return "Bilinmiyor"

    # Zaten okunabilir metin ise (örn: '4.2 MB') olduğu gibi bırak
    if not text.isdigit():
        try:
            num = float(text)
        except ValueError:
            return text
    else:
        num = float(int(text))

    if num < 0:
        return "Bilinmiyor"

    units = ("B", "KB", "MB", "GB", "TB")
    unit_idx = 0
    while num >= 1024.0 and unit_idx < len(units) - 1:
        num /= 1024.0
        unit_idx += 1

    if unit_idx == 0:
        return f"{int(num)} B"
    if num >= 100:
        return f"{num:.0f} {units[unit_idx]}"
    if num >= 10:
        return f"{num:.1f} {units[unit_idx]}"
    return f"{num:.2f} {units[unit_idx]}"


def map_column_indices(column_names: List[str]) -> Optional[Dict[str, int]]:
    """Verilen sütun adlarından hedef alanların indeks haritasını çıkarır."""
    normalized = {name.strip().strip("`").lower(): idx for idx, name in enumerate(column_names)}
    mapping: Dict[str, int] = {}
    for target, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in normalized:
                mapping[target] = normalized[alias]
                break
    # En azından title ve md5 bulunmalı
    if "title" in mapping and "md5" in mapping:
        return mapping
    return None


def _unescape_mysql_string(raw: str) -> str:
    """MySQL kaçış karakterlerini (\\', \\\\, \\n vb.) çözer."""
    out: List[str] = []
    n = len(raw)
    i = 0
    while i < n:
        bs = raw.find("\\", i)
        if bs == -1:
            out.append(raw[i:])
            break
        if bs > i:
            out.append(raw[i:bs])
        if bs + 1 < n:
            esc = raw[bs + 1]
            out.append(UNESCAPE_MAP.get(esc, esc))
            i = bs + 2
        else:
            out.append("\\")
            break
    return "".join(out)


def iter_mysql_tuples(values_chunk: str) -> Iterator[List[str]]:
    """
    MySQL INSERT ... VALUES (...), (...); ifadesinin VALUES sonrası kısmından
    satır demetlerini (tuple) C-hızında str.find() sıçramalarıyla akış halinde ayıklar.
    Kaçış karakterleri (\\', \\\\, '') ve tırnak içi virgül/parantezleri güvenle işler.
    """
    n = len(values_chunk)
    find = values_chunk.find
    i = 0

    while i < n:
        # Bir sonraki '(' karakterine atla
        paren = find("(", i)
        if paren == -1:
            break
        i = paren + 1
        fields: List[str] = []

        while i < n:
            ch = values_chunk[i]
            while ch in " \t\r\n":
                i += 1
                if i >= n:
                    break
                ch = values_chunk[i]
            if i >= n:
                break

            if ch == ")":
                i += 1
                break

            if ch == "'":
                # Tırnak içi metin değeri (C-hızlı hızlı yol)
                i += 1
                start = i
                has_escape = False
                while True:
                    q = find("'", i)
                    if q == -1:
                        raw_str = values_chunk[start:]
                        i = n
                        break
                    bs = find("\\", i, q)
                    if bs != -1:
                        # Kapanış tırnağından önce ters eğik çizgi var
                        has_escape = True
                        # Ardışık ters eğik çizgi sayısını kontrol et
                        # Eğer tek sayıdaysa bu tırnak kaçışlıdır (\')
                        k = q - 1
                        while k >= start and values_chunk[k] == "\\":
                            k -= 1
                        if (q - 1 - k) % 2 == 1:
                            i = q + 1
                            continue
                    # Çift tek-tırnak ('') kaçışı kontrolü
                    if q + 1 < n and values_chunk[q + 1] == "'":
                        has_escape = True
                        i = q + 2
                        continue
                    raw_str = values_chunk[start:q]
                    i = q + 1
                    break

                if has_escape:
                    if "''" in raw_str:
                        raw_str = raw_str.replace("''", "'")
                    if "\\" in raw_str:
                        raw_str = _unescape_mysql_string(raw_str)
                fields.append(raw_str)
            else:
                # Tırnaksız değer (sayı, NULL vb.)
                c_pos = find(",", i)
                p_pos = find(")", i)
                if c_pos != -1 and (p_pos == -1 or c_pos < p_pos):
                    end = c_pos
                elif p_pos != -1:
                    end = p_pos
                else:
                    end = n
                token = values_chunk[i:end].strip()
                fields.append("" if token.upper() == "NULL" else token)
                i = end

            if i < n:
                nxt = values_chunk[i]
                while nxt in " \t\r\n":
                    i += 1
                    if i >= n:
                        break
                    nxt = values_chunk[i]
                if i < n:
                    if nxt == ",":
                        i += 1
                        continue
                    if nxt == ")":
                        i += 1
                        break

        if fields:
            yield fields


def extract_book_row(
    fields: List[str],
    col_map: Dict[str, int],
    fallback_id: int,
) -> Optional[Tuple[int, str, str, str, str, str, str, str]]:
    """Ayıklanan ham tuple alanlarından 8 sütunlu kitap kaydını oluşturur."""
    max_needed = max(col_map.values())
    if len(fields) <= max_needed:
        if len(fields) == 8:
            col_map = COMPACT_8_INDICES
        else:
            return None

    def get_val(key: str) -> str:
        idx = col_map.get(key)
        if idx is None or idx >= len(fields):
            return ""
        return fields[idx].strip()

    title = get_val("title")
    md5 = get_val("md5").lower()

    # Başlık yoksa veya geçerli bir kayıt değilse atla
    if not title:
        return None
    if md5 and len(md5) > 32:
        md5 = md5[:32]

    raw_id = get_val("id")
    try:
        book_id = int(raw_id) if raw_id else fallback_id
    except ValueError:
        book_id = fallback_id

    author = get_val("author") or "Bilinmeyen Yazar"
    year = get_val("year")
    language = get_val("language") or "Bilinmiyor"
    extension = get_val("extension").lower().lstrip(".") or "unknown"
    filesize = format_filesize(get_val("filesize"))

    return (book_id, title, author, year, language, extension, filesize, md5)


def init_database(db_path: Path) -> sqlite3.Connection:
    """Yeni SQLite veritabanını oluşturur ve toplu aktarım için optimize eder."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA synchronous = OFF;")
    conn.execute("PRAGMA journal_mode = MEMORY;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    conn.execute("PRAGMA cache_size = -128000;")  # 128 MB bellek önbelleği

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
    return conn


def finalize_database(conn: sqlite3.Connection) -> None:
    """İndeksleri ve FTS5 tam metin arama tablosunu oluşturur."""
    print("\n[*] İndeksler oluşturuluyor...")
    conn.execute("CREATE INDEX idx_books_extension ON books(extension);")
    conn.execute("CREATE INDEX idx_books_language ON books(language COLLATE NOCASE);")
    conn.execute("CREATE INDEX idx_books_md5 ON books(md5);")
    conn.execute("CREATE INDEX idx_books_source ON books(source);")

    print("[*] FTS5 tam metin arama (Full-Text Search) tablosu oluşturuluyor...")
    t0 = time.perf_counter()
    # External content FTS5: metinleri kopyalamadan minimum disk alanı kullanır
    conn.execute(
        """
        CREATE VIRTUAL TABLE books_fts USING fts5(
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
    elapsed = time.perf_counter() - t0
    print(f"[+] FTS5 indeksi {elapsed:.2f} saniyede oluşturuldu.")

    conn.execute("PRAGMA journal_mode = DELETE;")
    conn.execute("PRAGMA synchronous = FULL;")
    conn.execute("PRAGMA optimize;")
    conn.commit()
    conn.close()


def print_progress(lines_read: int, rows_inserted: int, start_time: float, final: bool = False) -> None:
    """Terminalde canlı ilerleme durumunu gösterir."""
    elapsed = max(time.perf_counter() - start_time, 0.001)
    rate = rows_inserted / elapsed
    end_char = "\n" if final else "\r"
    sys.stdout.write(
        f"\r[*] İşlenen SQL satırı: {lines_read:,} | "
        f"Aktarılan kitap: {rows_inserted:,} | "
        f"Hız: {rate:,.0f} kitap/sn | "
        f"Süre: {elapsed:.1f} sn   {end_char}"
    )
    sys.stdout.flush()


def _has_other_sources(db_path: Path) -> bool:
    """Mevcut books.db içinde libgen_nonfiction dışında (ör. libgen_fiction) kayıt var mı kontrol eder."""
    if not db_path.exists():
        return False
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='books'"
        ).fetchone()
        if not tbl:
            return False
        cols = {row[1].lower() for row in conn.execute("PRAGMA table_info(books)").fetchall()}
        if "source" not in cols:
            return False
        other_cnt = conn.execute(
            "SELECT COUNT(*) FROM books WHERE source != 'libgen_nonfiction'"
        ).fetchone()[0]
        return other_cnt > 0
    finally:
        conn.close()


def import_from_sql(
    sql_path: Path,
    db_path: Path,
    batch_size: int = 50_000,
    target_table: Optional[str] = None,
    preserve_other_sources: bool = True,
) -> None:
    """
    MySQL dump dosyasını satır satır okuyarak SQLite veritabanına aktarır.
    Mevcut veritabanında `libgen_fiction` gibi diğer kaynaklar varsa bunları koruyarak
    yalnızca `libgen_nonfiction` kayıtlarını güncel sürümle değiştirir.
    """
    if not sql_path.exists():
        print(f"[HATA] SQL dosyası bulunamadı: {sql_path}", file=sys.stderr)
        print(
            "Lütfen 'libgen_compact.sql' dosyasını 'data/' klasörüne yerleştirin "
            "veya test verisi için '--sample' parametresini kullanın.",
            file=sys.stderr,
        )
        sys.exit(1)

    file_size_str = format_filesize(str(sql_path.stat().st_size))
    print(f"[*] Kaynak dosya: {sql_path} ({file_size_str})")
    print(f"[*] Hedef veritabanı: {db_path}")

    in_place_update = preserve_other_sources and _has_other_sources(db_path)
    tmp_db_path = db_path.with_suffix(".db.tmp")

    if in_place_update:
        print("[*] Mevcut diğer kaynaklar (örn. libgen_fiction) tespit edildi -> KORUMA MODU aktif!")
        conn = sqlite3.connect(str(db_path), timeout=30.0)
        conn.execute("PRAGMA synchronous = OFF;")
        conn.execute("PRAGMA journal_mode = MEMORY;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        conn.execute("PRAGMA cache_size = -128000;")

        existing_nf = conn.execute(
            "SELECT COUNT(*) FROM books WHERE source = 'libgen_nonfiction'"
        ).fetchone()[0]
        existing_other = conn.execute(
            "SELECT COUNT(*) FROM books WHERE source != 'libgen_nonfiction'"
        ).fetchone()[0]
        print(
            f"[*] Mevcut kayıtlar -> libgen_nonfiction: {existing_nf:,} (güncellenecek) | "
            f"diğer kaynaklar: {existing_other:,} (korunacak)"
        )

        print("[*] Eski libgen_nonfiction kayıtları ve ikincil indeksler temizleniyor...")
        for idx_name in (
            "idx_books_extension",
            "idx_books_language",
            "idx_books_md5",
            "idx_books_source",
        ):
            conn.execute(f"DROP INDEX IF EXISTS {idx_name};")
        conn.execute("DELETE FROM books WHERE source = 'libgen_nonfiction';")
        conn.commit()

        insert_sql = (
            "INSERT INTO books "
            "(title, author, year, language, extension, filesize, md5, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'libgen_nonfiction')"
        )
    else:
        conn = init_database(tmp_db_path)
        insert_sql = (
            "INSERT OR REPLACE INTO books "
            "(id, title, author, year, language, extension, filesize, md5, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'libgen_nonfiction')"
        )

    print("[*] Streaming okuma başlatılıyor (düşük RAM modu)...")
    cursor = conn.cursor()

    table_schemas: Dict[str, Optional[Dict[str, int]]] = {}
    current_create_table: Optional[str] = None
    current_create_cols: List[str] = []

    active_insert_table: Optional[str] = None
    active_col_map: Optional[Dict[str, int]] = None

    batch: List[Tuple] = []
    lines_read = 0
    rows_inserted = 0
    next_fallback_id = 1
    start_time = time.perf_counter()
    last_print = start_time

    try:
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

                # INSERT INTO satırlarını yakala
                values_payload: Optional[str] = None
                insert_match = INSERT_PREFIX_RE.match(raw_line)
                if insert_match:
                    tbl_name = insert_match.group(1).lower()
                    if target_table and tbl_name != target_table.lower():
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
                        col_map = LIBGEN_DEFAULT_INDICES

                    if col_map is None:
                        active_insert_table = None
                        active_col_map = None
                        continue

                    active_insert_table = tbl_name
                    active_col_map = col_map
                    values_payload = raw_line[insert_match.end():]
                elif active_insert_table is not None and active_col_map is not None:
                    # Çok satırlı INSERT ifadesinin devam satırı
                    values_payload = raw_line

                if values_payload and active_col_map is not None:
                    for fields in iter_mysql_tuples(values_payload):
                        row = extract_book_row(fields, active_col_map, next_fallback_id)
                        if row is not None:
                            if in_place_update:
                                # Otomatik id atayarak mevcut libgen_fiction ID'leriyle çakışmayı önle
                                batch.append(row[1:])
                            else:
                                batch.append(row)
                                next_fallback_id = max(next_fallback_id, row[0] + 1)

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

        if in_place_update:
            print("\n[*] İndeksler yeniden oluşturuluyor...")
            t_idx = time.perf_counter()
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_extension ON books(extension);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_language ON books(language COLLATE NOCASE);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_md5 ON books(md5);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_source ON books(source);")
            conn.commit()
            print(f"[+] İndeksler {time.perf_counter() - t_idx:.2f} saniyede oluşturuldu.")

            print("[*] FTS5 tam metin arama tablosu yeniden oluşturuluyor (rebuild)...")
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

            src_counts = dict(
                conn.execute("SELECT source, COUNT(*) FROM books GROUP BY source").fetchall()
            )
            total_all = sum(src_counts.values())
            conn.close()
            db_size_str = format_filesize(str(db_path.stat().st_size))
            print(f"[+] Güncelleme tamamlandı! Yeni libgen_nonfiction: {rows_inserted:,}")
            print(f"[+] Kaynak dağılımı: {src_counts} | Toplam: {total_all:,}")
            print(f"[+] Veritabanı boyutu: {db_size_str} ({db_path})")
        else:
            finalize_database(conn)
            os.replace(tmp_db_path, db_path)
            db_size_str = format_filesize(str(db_path.stat().st_size))
            print(f"[+] İşlem tamamlandı! Toplam {rows_inserted:,} kitap kaydedildi.")
            print(f"[+] Veritabanı boyutu: {db_size_str} ({db_path})")

    except Exception:
        conn.close()
        if not in_place_update and tmp_db_path.exists():
            tmp_db_path.unlink()
        raise


def _make_md5(seed: str) -> str:
    return hashlib.md5(seed.encode("utf-8")).hexdigest()


SAMPLE_BOOKS: List[Tuple[str, str, str, str, str, int]] = [
    ("Clean Code: A Handbook of Agile Software Craftsmanship", "Robert C. Martin", "2008", "English", "pdf", 3_420_160),
    ("Designing Data-Intensive Applications", "Martin Kleppmann", "2017", "English", "epub", 14_890_240),
    ("Introduction to Algorithms (4th Edition)", "Thomas H. Cormen, Charles E. Leiserson, Ronald L. Rivest, Clifford Stein", "2022", "English", "pdf", 18_450_000),
    ("Structure and Interpretation of Computer Programs", "Harold Abelson, Gerald Jay Sussman", "1996", "English", "pdf", 4_190_000),
    ("The Pragmatic Programmer: Your Journey to Mastery", "David Thomas, Andrew Hunt", "2019", "English", "epub", 6_720_000),
    ("Deep Learning", "Ian Goodfellow, Yoshua Bengio, Aaron Courville", "2016", "English", "pdf", 22_340_000),
    ("Fluent Python: Clear, Concise, and Effective Programming", "Luciano Ramalho", "2022", "English", "pdf", 12_580_000),
    ("Operating Systems: Three Easy Pieces", "Remzi H. Arpaci-Dusseau, Andrea C. Arpaci-Dusseau", "2018", "English", "pdf", 9_120_000),
    ("Computer Systems: A Programmer's Perspective", "Randal E. Bryant, David R. O'Hallaron", "2015", "English", "pdf", 15_900_000),
    ("Artificial Intelligence: A Modern Approach", "Stuart Russell, Peter Norvig", "2020", "English", "pdf", 28_640_000),
    ("Database Internals: A Deep Dive into How Distributed Data Systems Work", "Alex Petrov", "2019", "English", "epub", 8_930_000),
    ("The Art of Computer Programming, Vol. 1: Fundamental Algorithms", "Donald E. Knuth", "1997", "English", "djvu", 11_400_000),
    ("Sapiens: Hayvanlardan Tanrılara İnsan Türünün Kısa Bir Tarihi", "Yuval Noah Harari", "2015", "Turkish", "epub", 2_840_000),
    ("Tutunamayanlar", "Oğuz Atay", "1972", "Turkish", "epub", 1_950_000),
    ("Saatleri Ayarlama Enstitüsü", "Ahmet Hamdi Tanpınar", "1961", "Turkish", "epub", 1_420_000),
    ("İnce Memed 1", "Yaşar Kemal", "1955", "Turkish", "pdf", 3_180_000),
    ("Kürk Mantolu Madonna", "Sabahattin Ali", "1943", "Turkish", "epub", 890_000),
    ("Bilgisayar Bilimine Giriş ve Python ile Programlama", "John V. Guttag", "2021", "Turkish", "pdf", 7_650_000),
    ("Feynman Fizik Dersleri - Cilt 1: Mekanik, Işınım ve Isı", "Richard P. Feynman, Robert B. Leighton, Matthew Sands", "2014", "Turkish", "pdf", 16_200_000),
    ("Evrenin Kısa Tarihi: Büyük Patlamadan Kara Deliklere", "Stephen Hawking", "1988", "Turkish", "epub", 2_310_000),
    ("Linear Algebra Done Right (4th Edition)", "Sheldon Axler", "2024", "English", "pdf", 5_480_000),
    ("Calculus: Early Transcendentals", "James Stewart", "2015", "English", "pdf", 34_100_000),
    ("Principles of Mathematical Analysis", "Walter Rudin", "1976", "English", "djvu", 6_150_000),
    ("Gödel, Escher, Bach: An Eternal Golden Braid", "Douglas R. Hofstadter", "1979", "English", "pdf", 19_800_000),
    ("Thinking, Fast and Slow", "Daniel Kahneman", "2011", "English", "epub", 3_620_000),
    ("Dune", "Frank Herbert", "1965", "English", "mobi", 2_450_000),
    ("Devlet (Politeia)", "Platon", "2006", "Turkish", "pdf", 2_190_000),
    ("Suç ve Ceza", "Fyodor Mihayloviç Dostoyevski", "1866", "Turkish", "epub", 1_780_000),
    ("Quantum Computation and Quantum Information", "Michael A. Nielsen, Isaac L. Chuang", "2010", "English", "pdf", 13_450_000),
    ("Hands-On Machine Learning with Scikit-Learn, Keras, and TensorFlow", "Aurélien Géron", "2022", "English", "pdf", 31_200_000),
]


def generate_sample_database(db_path: Path) -> None:
    """Test amaçlı 30 örnek kitapla sahte bir books.db oluşturur."""
    print(f"[*] Örnek (sample) veritabanı oluşturuluyor: {db_path}")
    start_time = time.perf_counter()
    tmp_db_path = db_path.with_suffix(".db.tmp")
    conn = init_database(tmp_db_path)

    rows = []
    for idx, (title, author, year, lang, ext, size_bytes) in enumerate(SAMPLE_BOOKS, start=1):
        md5 = _make_md5(f"{idx}:{title}:{author}:{ext}")
        rows.append((idx, title, author, year, lang, ext, format_filesize(str(size_bytes)), md5))

    conn.executemany(
        "INSERT INTO books (id, title, author, year, language, extension, filesize, md5) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    print_progress(len(rows), len(rows), start_time, final=True)
    finalize_database(conn)

    os.replace(tmp_db_path, db_path)
    db_size_str = format_filesize(str(db_path.stat().st_size))
    print(f"[+] Test veritabanı hazır! {len(rows)} örnek kitap eklendi ({db_size_str}).")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="LibGen MySQL dump (libgen_compact.sql) -> SQLite FTS5 dönüştürücü"
    )
    parser.add_argument(
        "--sample",
        action="store_true",
        help="30 örnek kitap verisiyle test amaçlı books.db oluşturur.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_SQL_PATH,
        help=f"Kaynak MySQL dump dosya yolu (varsayılan: {DEFAULT_SQL_PATH})",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Çıktı SQLite veritabanı yolu (varsayılan: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50_000,
        help="SQLite toplu yazma (commit) boyutu (varsayılan: 50000)",
    )
    parser.add_argument(
        "--table",
        type=str,
        default=None,
        help="Yalnızca belirli bir MySQL tablosunu aktar (opsiyonel).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.sample:
        generate_sample_database(args.db)
    else:
        import_from_sql(
            sql_path=args.input,
            db_path=args.db,
            batch_size=max(100, args.batch_size),
            target_table=args.table,
        )


if __name__ == "__main__":
    main()
