#!/usr/bin/env python3
"""
Kompakt Veritabanı Yedekleme ve Geri Yükleme Aracı (SQLite + Zstandard)

`books.db` içindeki yeniden üretilebilir FTS5 ve ikincil indeksleri dışarıda
bırakarak yalnızca `books` tablosunu tutarlı biçimde dışa aktarır ve çok
çekirdekli `zstd` sıkıştırmasıyla (~3-4 GB) tek bir `.db.zst` yedek dosyası üretir.

Geri yükleme (`--restore`) modunda sıkıştırılmış dosyayı açar, tüm indeksleri
ve FTS5 tam metin arama tablosunu otomatik olarak yeniden kurar.

Kullanım:
    python backup_db.py
    python backup_db.py --level 9 --output backups/books_backup.db.zst
    python backup_db.py --restore backups/books_backup_2026-12-28.db.zst
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

import zstandard as zstd

from import_libgen import format_filesize

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "books.db"
DEFAULT_BACKUP_DIR = BASE_DIR / "backups"
CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB streaming bloğu


def create_compact_backup(
    db_path: Path,
    output_path: Path,
    level: int = 6,
) -> Path:
    """books tablosunu indekssiz kompakt SQLite'a kopyalar ve zstd ile sıkıştırır."""
    if not db_path.exists():
        print(f"[HATA] Veritabanı bulunamadı: {db_path}", file=sys.stderr)
        sys.exit(1)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_sqlite = output_path.with_suffix(".raw.db.tmp")
    tmp_zst = output_path.with_suffix(".zst.tmp")

    orig_size = db_path.stat().st_size
    print(f"[*] Kaynak veritabanı : {db_path} ({format_filesize(str(orig_size))})")
    print(f"[*] Hedef yedek       : {output_path} (zstd level={level}, çok çekirdekli)")

    t_total = time.perf_counter()

    try:
        if tmp_sqlite.exists():
            tmp_sqlite.unlink()
        if tmp_zst.exists():
            tmp_zst.unlink()

        # 1. Yalnızca books tablosunu (indeks ve FTS5 olmadan) yeni SQLite dosyasına aktar
        print("[1/3] Yalnızca 'books' tablosu indekssiz olarak kopyalanıyor (C-hızı SQLite)...")
        t1 = time.perf_counter()

        dst = sqlite3.connect(str(tmp_sqlite), timeout=60.0)
        try:
            dst.execute("PRAGMA page_size = 16384;")
            dst.execute("PRAGMA journal_mode = OFF;")
            dst.execute("PRAGMA synchronous = OFF;")
            dst.execute("PRAGMA temp_store = MEMORY;")
            dst.execute("PRAGMA cache_size = -256000;")

            dst.execute(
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

            # Kaynak DB'yi bağla
            dst.execute("ATTACH DATABASE ? AS src;", (str(db_path.resolve()),))

            src_cols = {
                row[1].lower() for row in dst.execute("PRAGMA src.table_info(books)").fetchall()
            }
            source_expr = "source" if "source" in src_cols else "'libgen_nonfiction'"

            dst.execute(
                f"INSERT INTO books (id, title, author, year, language, extension, filesize, md5, source) "
                f"SELECT id, title, author, year, language, extension, filesize, md5, {source_expr} "
                f"FROM src.books;"
            )
            dst.commit()
            row_count = dst.execute("SELECT COUNT(*) FROM books").fetchone()[0]
            dst.execute("DETACH DATABASE src;")
        finally:
            dst.close()

        raw_size = tmp_sqlite.stat().st_size
        dt1 = time.perf_counter() - t1
        print(
            f"[+] {row_count:,} kayıt kopyalandı -> ham boyut: {format_filesize(str(raw_size))} "
            f"({dt1:.1f} sn)"
        )

        # 2. Çok çekirdekli Zstandard streaming sıkıştırma + SHA-256 hesaplama
        print(f"[2/3] Zstandard (level={level}) ile sıkıştırılıyor...")
        t2 = time.perf_counter()
        cctx = zstd.ZstdCompressor(level=level, threads=-1)
        sha256 = hashlib.sha256()

        bytes_read = 0
        last_print = t2
        with open(tmp_sqlite, "rb") as src_fh, open(tmp_zst, "wb") as dst_fh:
            with cctx.stream_writer(dst_fh, closefd=False) as compressor:
                while True:
                    chunk = src_fh.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    compressor.write(chunk)
                    bytes_read += len(chunk)

                    now = time.perf_counter()
                    if now - last_print >= 1.0:
                        pct = (bytes_read / max(raw_size, 1)) * 100.0
                        speed_mb = (bytes_read / (1024 * 1024)) / max(now - t2, 0.001)
                        sys.stdout.write(
                            f"\r[*] Sıkıştırma: %{pct:5.1f} | "
                            f"{format_filesize(str(bytes_read))} / {format_filesize(str(raw_size))} | "
                            f"{speed_mb:.0f} MB/sn   "
                        )
                        sys.stdout.flush()
                        last_print = now

        dt2 = time.perf_counter() - t2
        final_size = tmp_zst.stat().st_size
        print(
            f"\r[+] Sıkıştırma tamamlandı: {format_filesize(str(final_size))} "
            f"({dt2:.1f} sn)                                        "
        )

        # 3. Geçici ham SQLite dosyasını sil, SHA-256 hesapla ve atomik olarak taşı
        print("[3/3] Bütünlük kontrolü (SHA-256) ve temizlik yapılıyor...")
        tmp_sqlite.unlink(missing_ok=True)
        with open(tmp_zst, "rb") as fh:
            while True:
                buf = fh.read(CHUNK_SIZE)
                if not buf:
                    break
                sha256.update(buf)
        digest = sha256.hexdigest()

        os.replace(tmp_zst, output_path)
        sha_path = output_path.with_suffix(output_path.suffix + ".sha256")
        sha_path.write_text(f"{digest}  {output_path.name}\n", encoding="utf-8")

        ratio = (1.0 - (final_size / max(orig_size, 1))) * 100.0
        total_dt = time.perf_counter() - t_total
        print("\n================ YEDEK ÖZETİ ================")
        print(f"Toplam Kayıt     : {row_count:,}")
        print(f"Orijinal books.db: {format_filesize(str(orig_size))}")
        print(f"İndekssiz Ham DB : {format_filesize(str(raw_size))}")
        print(f"Sıkıştırılmış    : {format_filesize(str(final_size))} (%{ratio:.1f} tasarruf)")
        print(f"SHA-256          : {digest}")
        print(f"Dosya            : {output_path}")
        print(f"Toplam Süre      : {total_dt:.1f} sn")
        print("=============================================")
        return output_path

    except Exception:
        tmp_sqlite.unlink(missing_ok=True)
        tmp_zst.unlink(missing_ok=True)
        raise


def restore_from_backup(backup_path: Path, db_path: Path) -> None:
    """Sıkıştırılmış .db.zst yedeğini açar, tüm indeksleri ve FTS5'i yeniden kurar."""
    if not backup_path.exists():
        print(f"[HATA] Yedek dosyası bulunamadı: {backup_path}", file=sys.stderr)
        sys.exit(1)

    tmp_db = db_path.with_suffix(".restore.db.tmp")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if tmp_db.exists():
        tmp_db.unlink()

    print(f"[*] Kaynak yedek : {backup_path} ({format_filesize(str(backup_path.stat().st_size))})")
    print(f"[*] Hedef DB     : {db_path}")

    t_total = time.perf_counter()
    try:
        # 1. Zstandard açma (streaming)
        print("[1/3] Yedek dosyası açılıyor (zstd streaming)...")
        t1 = time.perf_counter()
        dctx = zstd.ZstdDecompressor()
        with open(backup_path, "rb") as src_fh, open(tmp_db, "wb") as dst_fh:
            dctx.copy_stream(src_fh, dst_fh, read_size=CHUNK_SIZE, write_size=CHUNK_SIZE)
        print(
            f"[+] Açıldı: {format_filesize(str(tmp_db.stat().st_size))} "
            f"({time.perf_counter() - t1:.1f} sn)"
        )

        # 2. İndeksleri ve FTS5 tablosunu yeniden oluştur
        conn = sqlite3.connect(str(tmp_db), timeout=60.0)
        try:
            conn.execute("PRAGMA synchronous = OFF;")
            conn.execute("PRAGMA journal_mode = MEMORY;")
            conn.execute("PRAGMA temp_store = MEMORY;")
            conn.execute("PRAGMA cache_size = -256000;")

            print("[2/3] İkincil indeksler oluşturuluyor...")
            t2 = time.perf_counter()
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_extension ON books(extension);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_language ON books(language COLLATE NOCASE);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_md5 ON books(md5);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_source ON books(source);")
            conn.commit()
            print(f"[+] İndeksler {time.perf_counter() - t2:.1f} sn içinde oluşturuldu.")

            print("[3/3] FTS5 tam metin arama indeksi yeniden kuruluyor (rebuild)...")
            t3 = time.perf_counter()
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
            print(f"[+] FTS5 indeksi {time.perf_counter() - t3:.1f} sn içinde kuruldu.")

            conn.execute("PRAGMA journal_mode = DELETE;")
            conn.execute("PRAGMA synchronous = FULL;")
            conn.execute("PRAGMA optimize;")
            conn.commit()

            src_counts = dict(
                conn.execute("SELECT source, COUNT(*) FROM books GROUP BY source").fetchall()
            )
            total_rows = sum(src_counts.values())
        finally:
            conn.close()

        os.replace(tmp_db, db_path)
        print(f"\n[+] Geri yükleme tamamlandı! Toplam {total_rows:,} kayıt ({src_counts})")
        print(f"[+] Veritabanı boyutu: {format_filesize(str(db_path.stat().st_size))} ({time.perf_counter() - t_total:.1f} sn)")
    except Exception:
        tmp_db.unlink(missing_ok=True)
        raise


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="books.db için kompakt zstd yedekleme ve geri yükleme aracı"
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Veritabanı yolu (varsayılan: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Çıktı yedek dosyası yolu (varsayılan: backups/books_backup_YYYY-MM-DD.db.zst)",
    )
    parser.add_argument(
        "--level",
        type=int,
        default=6,
        help="Zstandard sıkıştırma seviyesi 1-19 (varsayılan: 6 — hız/boyut dengesi)",
    )
    parser.add_argument(
        "--restore",
        type=Path,
        default=None,
        help="Belirtilen .db.zst yedek dosyasından books.db'yi geri yükler.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.restore is not None:
        restore_from_backup(args.restore, args.db)
        return

    if args.output is not None:
        out_path = args.output
    else:
        today = datetime.now().strftime("%Y-%m-%d")
        out_path = DEFAULT_BACKUP_DIR / f"books_backup_{today}.db.zst"

    create_compact_backup(
        db_path=args.db,
        output_path=out_path,
        level=max(1, min(19, args.level)),
    )


if __name__ == "__main__":
    main()
