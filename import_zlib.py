#!/usr/bin/env python3
"""
Z-Library Metadata (.jsonl.seekable.zst) -> SQLite (books.db) Streaming Aktarıcı

`data/zlib/` klasöründeki 21.4 GB boyutundaki `.jsonl.seekable.zst` dosyasını
diske açmadan (`zstandard` + `io.TextIOWrapper` ile streaming) satır satır okur,
YALNIZCA Türkçe ve İngilizce kayıtları filtreler, mevcut `books.db` içinde
aynı MD5 varsa atlayarak yeni kayıtları `source = 'zlibrary'` etiketiyle ekler
ve ardından FTS5 arama indeksini günceller.

Kullanım:
    python import_zlib.py
    python import_zlib.py --input data/zlib/annas_archive_meta__...jsonl.seekable.zst
    python import_zlib.py --cleanup   # Doğrulama sonrası data/zlib içindeki .zst dosyasını temizler
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import zstandard as zstd

from import_libgen import format_filesize

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_ZLIB_DIR = BASE_DIR / "data" / "zlib"
DEFAULT_DB_PATH = BASE_DIR / "books.db"
SOURCE_LABEL = "zlibrary"

MD5_RE = re.compile(r"^[a-fA-F0-9]{32}$")
LANG_SPLIT_RE = re.compile(r"[,;/|()]+")

TURKISH_TOKENS = {"turkish", "tr", "tur", "türkçe", "turkce"}
ENGLISH_TOKENS = {"english", "en", "eng"}


def find_default_zst_file() -> Optional[Path]:
    """data/zlib/ klasöründeki en büyük .zst dosyasını otomatik bulur."""
    if not DEFAULT_ZLIB_DIR.exists():
        return None
    candidates = sorted(
        DEFAULT_ZLIB_DIR.rglob("*.zst"),
        key=lambda p: p.stat().st_size if p.exists() else 0,
        reverse=True,
    )
    return candidates[0] if candidates else None


def normalize_target_language(raw_lang: Any) -> Optional[str]:
    """
    Yalnızca Türkçe ve İngilizce kayıtları kabul eder (esnek eşleştirme).
    Eşleşmezse None döndürür.
    """
    if raw_lang is None:
        return None

    if isinstance(raw_lang, list):
        raw_text = ",".join(str(x) for x in raw_lang if x is not None)
    else:
        raw_text = str(raw_lang)

    cleaned = raw_text.strip().lower()
    if not cleaned:
        return None

    if cleaned in TURKISH_TOKENS:
        return "Turkish"
    if cleaned in ENGLISH_TOKENS:
        return "English"

    tokens = [t.strip() for t in LANG_SPLIT_RE.split(cleaned) if t.strip()]
    has_tr = any(t in TURKISH_TOKENS for t in tokens)
    has_en = any(t in ENGLISH_TOKENS for t in tokens)
    if has_tr:
        return "Turkish"
    if has_en:
        return "English"
    return None


def _pick_first_str(meta: Dict[str, Any], obj: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    for k in keys:
        val = meta.get(k)
        if val is None or val == "":
            val = obj.get(k)
        if val is None or val == "":
            continue
        if isinstance(val, list):
            parts = [str(x).strip() for x in val if x is not None and str(x).strip()]
            if parts:
                return ", ".join(parts[:4])
        else:
            s = str(val).strip()
            if s:
                return s
    return ""


def _pick_md5(meta: Dict[str, Any], obj: Dict[str, Any]) -> str:
    for k in ("md5", "md5_reported"):
        val = meta.get(k) or obj.get(k)
        if val:
            s = str(val).strip().lower()
            if MD5_RE.match(s):
                return s
    return ""


def parse_zlib_line(raw_line: str) -> Optional[Tuple[str, str, str, str, str, str, str, str, str]]:
    """
    Tek bir JSONL satırından Türkçe veya İngilizce kitap kaydını ayıklar.
    Dönüş: (title, author, year, language, extension, filesize, md5, source, md5_for_check)
    """
    line = raw_line.strip()
    if not line:
        return None

    try:
        obj = json.loads(line)
    except (ValueError, TypeError):
        return None

    if not isinstance(obj, dict):
        return None

    meta = obj.get("metadata")
    if not isinstance(meta, dict):
        meta = obj

    # Dil filtresi (yalnızca Türkçe ve İngilizce)
    raw_lang = meta.get("language")
    if raw_lang is None:
        raw_lang = meta.get("languages")
    if raw_lang is None:
        raw_lang = obj.get("language")
    language = normalize_target_language(raw_lang)
    if language is None:
        return None

    title = _pick_first_str(meta, obj, ("title",))
    if not title:
        return None

    md5 = _pick_md5(meta, obj)
    if not md5:
        return None

    author = _pick_first_str(meta, obj, ("author", "authors")) or "Bilinmeyen Yazar"
    year_raw = _pick_first_str(meta, obj, ("year",))
    year = "" if year_raw in ("0", "None", "null") else year_raw[:14]

    ext_raw = _pick_first_str(meta, obj, ("extension", "format")).lower().lstrip(".")
    extension = ext_raw or "unknown"

    size_raw = meta.get("filesize")
    if not size_raw:
        size_raw = meta.get("filesize_reported")
    if not size_raw:
        size_raw = obj.get("filesize")
    filesize = format_filesize(str(size_raw)) if size_raw else "Bilinmiyor"

    return (title, author, year, language, extension, filesize, md5, SOURCE_LABEL, md5)


def ensure_schema_and_indexes(conn: sqlite3.Connection) -> None:
    """books tablosunun, source sütununun ve md5 indeksinin hazır olduğunu doğrular."""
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
    else:
        cols = {row[1].lower() for row in conn.execute("PRAGMA table_info(books)").fetchall()}
        if "source" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN source TEXT NOT NULL DEFAULT 'libgen_nonfiction';"
            )
            conn.commit()

    # MD5 tekilleştirme sorgusunun hızlı çalışması için md5 indeksi mutlaka mevcut olmalı
    conn.execute("CREATE INDEX IF NOT EXISTS idx_books_md5 ON books(md5);")
    conn.commit()


def import_zlib_zst(
    zst_path: Path,
    db_path: Path,
    batch_size: int = 10_000,
    cleanup: bool = False,
) -> None:
    """Z-Library .jsonl.seekable.zst dosyasını diske açmadan streaming olarak books.db'ye aktarır."""
    if not zst_path.exists():
        print(f"[HATA] .zst dosyası bulunamadı: {zst_path}", file=sys.stderr)
        print("Lütfen önce torrent indirmesinin tamamlandığından emin olun.", file=sys.stderr)
        sys.exit(1)

    zst_size = format_filesize(str(zst_path.stat().st_size))
    print(f"[*] Kaynak arşiv : {zst_path} ({zst_size})")
    print(f"[*] Hedef DB     : {db_path}")
    print("[*] Filtre       : Yalnızca Türkçe ve İngilizce (MD5 tekilleştirmeli)")
    print("[*] Streaming okuma başlatılıyor (diske açmadan, düşük RAM)...")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=60.0)
    conn.isolation_level = None  # Açık BEGIN TRANSACTION / COMMIT kontrolü

    # MD5 çakışmasında mevcut LibGen/Fiction kayıtlarını koruyup yeni Z-Library kayıtlarını ekler
    insert_sql = (
        "INSERT OR IGNORE INTO books "
        "(title, author, year, language, extension, filesize, md5, source) "
        "SELECT ?, ?, ?, ?, ?, ?, ?, ? "
        "WHERE NOT EXISTS (SELECT 1 FROM books WHERE md5 = ?)"
    )

    try:
        ensure_schema_and_indexes(conn)

        conn.execute("PRAGMA synchronous = OFF;")
        conn.execute("PRAGMA journal_mode = MEMORY;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        conn.execute("PRAGMA cache_size = -512000;")  # 512 MB önbellek (idx_books_md5 RAM'de sıcak kalır)

        existing_before = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        print(f"[*] Aktarım öncesi toplam kayıt: {existing_before:,}")

        # Yalnızca idx_books_md5 bırakılır; diğer 3 indeks toplu aktarım sonunda hızla yeniden kurulur
        print("[*] Toplu aktarım için ikincil indeksler (md5 hariç) geçici olarak kaldırılıyor...")
        for idx_name in ("idx_books_extension", "idx_books_language", "idx_books_source"):
            conn.execute(f"DROP INDEX IF EXISTS {idx_name};")

        cursor = conn.cursor()
        batch: List[Tuple[str, str, str, str, str, str, str, str, str]] = []
        lines_read = 0
        matched_lang = 0
        inserted_total = 0
        tr_matched = 0
        en_matched = 0
        start_time = time.perf_counter()

        def flush_batch() -> None:
            nonlocal inserted_total
            if not batch:
                return
            before_changes = conn.total_changes
            conn.execute("BEGIN TRANSACTION;")
            cursor.executemany(insert_sql, batch)
            conn.execute("COMMIT;")
            inserted_total += conn.total_changes - before_changes
            batch.clear()

        dctx = zstd.ZstdDecompressor()
        with open(zst_path, "rb") as raw_fh:
            # read_across_frames=True: .seekable.zst çoklu zstd çerçevelerini baştan sona okur
            with dctx.stream_reader(raw_fh, read_across_frames=True) as reader:
                text_stream = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
                for raw_line in text_stream:
                    lines_read += 1
                    row = parse_zlib_line(raw_line)
                    if row is not None:
                        matched_lang += 1
                        if row[3] == "Turkish":
                            tr_matched += 1
                        else:
                            en_matched += 1
                        batch.append(row)
                        if len(batch) >= batch_size:
                            flush_batch()

                    if lines_read % 100_000 == 0:
                        elapsed = max(time.perf_counter() - start_time, 0.001)
                        rate = lines_read / elapsed
                        print(
                            f"[*] Okunan: {lines_read:,} | TR/EN eşleşen: {matched_lang:,} "
                            f"(TR: {tr_matched:,}, EN: {en_matched:,}) | "
                            f"Yeni eklenen: {inserted_total:,} | "
                            f"Hız: {rate:,.0f} satır/sn | Süre: {elapsed:.1f} sn",
                            flush=True,
                        )

        flush_batch()
        elapsed_all = max(time.perf_counter() - start_time, 0.001)
        print(
            f"\n[+] Streaming okuma bitti! Okunan satır: {lines_read:,} | "
            f"TR/EN eşleşen: {matched_lang:,} (TR: {tr_matched:,}, EN: {en_matched:,}) | "
            f"Yeni eklenen Z-Library: {inserted_total:,} ({elapsed_all:.1f} sn)"
        )

        print("[*] İndeksler doğrulanıyor...")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_extension ON books(extension);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_language ON books(language COLLATE NOCASE);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_md5 ON books(md5);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_source ON books(source);")

        print("[*] FTS5 tam metin arama indeksi güncelleniyor (rebuild)...")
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
        print(f"[+] FTS5 indeksi {time.perf_counter() - t_fts:.2f} saniyede güncellendi.")

        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.execute("PRAGMA journal_mode = DELETE;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("PRAGMA optimize;")

        src_counts = dict(
            conn.execute("SELECT source, COUNT(*) FROM books GROUP BY source").fetchall()
        )
        total_after = sum(src_counts.values())
        db_size_str = format_filesize(str(db_path.stat().st_size))
        print(f"[+] Kaynak dağılımı: {src_counts}")
        print(f"[+] Veritabanı toplamı: {total_after:,} kitap ({db_size_str})")

        if cleanup and src_counts.get(SOURCE_LABEL, 0) > 0:
            print(f"[*] Geçici arşiv siliniyor: {zst_path}")
            zst_path.unlink(missing_ok=True)
            print("[+] Geçici .zst dosyası temizlendi.")
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Z-Library (.jsonl.seekable.zst) -> books.db streaming aktarıcı (yalnızca TR & EN)"
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Kaynak .jsonl.seekable.zst dosya yolu (varsayılan: data/zlib/*.zst)",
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
        default=10_000,
        help="SQLite toplu yazma (commit) boyutu (varsayılan: 10000)",
    )
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="Aktarım doğrulandıktan sonra kaynak .zst dosyasını otomatik siler.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    zst_path = args.input if args.input is not None else find_default_zst_file()
    if zst_path is None:
        print(
            f"[HATA] {DEFAULT_ZLIB_DIR} içinde herhangi bir .zst dosyası bulunamadı. "
            "Önce aria2c indirmesinin tamamlanmasını bekleyin veya --input ile yolu belirtin.",
            file=sys.stderr,
        )
        sys.exit(1)
    import_zlib_zst(
        zst_path=zst_path,
        db_path=args.db,
        batch_size=max(500, args.batch_size),
        cleanup=args.cleanup,
    )


if __name__ == "__main__":
    main()
