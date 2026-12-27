#!/usr/bin/env python3
"""
Yerel Mini Kitap ve Makale Arama Motoru - FastAPI Backend
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "books.db"
CONFIG_PATH = BASE_DIR / "config.json"
STATIC_DIR = BASE_DIR / "static"

PER_PAGE = 25
OPENALEX_WORKS_URL = "https://api.openalex.org/works"
OPENALEX_HEADERS = {
    "User-Agent": "LocalMetaSearch/1.0 (http://localhost:8000; open-source-local-client)",
    "Accept": "application/json",
}

DEFAULT_CONFIG: Dict[str, List[str]] = {
    "book_mirrors": [
        "https://libgen.li/ads.php?md5={md5}",
        "https://libgen.gs/ads.php?md5={md5}",
        "https://libgen.la/ads.php?md5={md5}",
        "https://libgen.bz/ads.php?md5={md5}",
    ],
    "scihub_mirrors": [
        "https://sci-hub.se/{doi}",
        "https://libgen.li/index.php?req={doi}",
    ],
}

MD5_RE = re.compile(r"^[a-fA-F0-9]{32}$")
TOKEN_RE = re.compile(r"[^\W_]+", flags=re.UNICODE)

# Esnek dil filtresi için eş anlamlı / kısaltma haritası
LANGUAGE_FILTER_MAP: Dict[str, tuple[List[str], List[str]]] = {
    "turkish": (["%turkish%", "%türk%", "%turkce%"], ["tr"]),
    "tr": (["%turkish%", "%türk%", "%turkce%"], ["tr"]),
    "türkçe": (["%turkish%", "%türk%", "%turkce%"], ["tr"]),
    "turkce": (["%turkish%", "%türk%", "%turkce%"], ["tr"]),
    "english": (["%english%"], ["en", "eng"]),
    "en": (["%english%"], ["en", "eng"]),
    "german": (["%german%", "%deutsch%"], ["de", "ger"]),
    "de": (["%german%", "%deutsch%"], ["de", "ger"]),
    "french": (["%french%", "%français%", "%francais%"], ["fr", "fre"]),
    "fr": (["%french%", "%français%", "%francais%"], ["fr", "fre"]),
    "russian": (["%russian%", "%русск%"], ["ru", "rus"]),
    "ru": (["%russian%", "%русск%"], ["ru", "rus"]),
    "spanish": (["%spanish%", "%español%", "%espanol%"], ["es", "spa"]),
    "es": (["%spanish%", "%español%", "%espanol%"], ["es", "spa"]),
    "italian": (["%italian%", "%italiano%"], ["it", "ita"]),
    "it": (["%italian%", "%italiano%"], ["it", "ita"]),
    "portuguese": (["%portuguese%", "%português%", "%portugues%"], ["pt", "por"]),
    "arabic": (["%arabic%", "%العربية%"], ["ar", "ara"]),
    "chinese": (["%chinese%", "%中文%"], ["zh", "chi"]),
}

VALID_YEAR_SQL = (
    "CASE WHEN CAST(b.year AS INTEGER) BETWEEN 1000 AND 2100 "
    "THEN CAST(b.year AS INTEGER) ELSE 0 END"
)

SIZE_BYTES_SQL = (
    "CASE "
    "WHEN b.filesize LIKE '% TB' THEN CAST(b.filesize AS REAL) * 1099511627776.0 "
    "WHEN b.filesize LIKE '% GB' THEN CAST(b.filesize AS REAL) * 1073741824.0 "
    "WHEN b.filesize LIKE '% MB' THEN CAST(b.filesize AS REAL) * 1048576.0 "
    "WHEN b.filesize LIKE '% KB' THEN CAST(b.filesize AS REAL) * 1024.0 "
    "WHEN b.filesize LIKE '% B'  THEN CAST(b.filesize AS REAL) "
    "ELSE 0.0 END"
)

ALLOWED_SORTS = {"relevance", "year_desc", "year_asc", "size_asc", "size_desc"}

# /api/stats için dosya (mtime, size) tabanlı hafif bellek önbelleği
_stats_cache: Dict[str, Any] = {"key": None, "data": None}


class MirrorConfig(BaseModel):
    book_mirrors: List[str] = Field(default_factory=list)
    scihub_mirrors: List[str] = Field(default_factory=list)


app = FastAPI(
    title="Yerel Mini Kitap ve Makale Arama Motoru",
    description="SQLite FTS5 yerel kitap araması ve OpenAlex canlı akademik makale araması.",
    version="1.0.0",
)


def format_bytes(size_bytes: int) -> str:
    num = float(max(0, size_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(num)} B"
            return f"{num:.1f} {unit}"
        num /= 1024.0
    return f"{size_bytes} B"


def load_config() -> Dict[str, List[str]]:
    """config.json dosyasını okur; yoksa varsayılan yapılandırmayı oluşturur."""
    if not CONFIG_PATH.exists():
        save_config(DEFAULT_CONFIG)
        return {
            "book_mirrors": list(DEFAULT_CONFIG["book_mirrors"]),
            "scihub_mirrors": list(DEFAULT_CONFIG["scihub_mirrors"]),
        }

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {
            "book_mirrors": list(DEFAULT_CONFIG["book_mirrors"]),
            "scihub_mirrors": list(DEFAULT_CONFIG["scihub_mirrors"]),
        }

    book_mirrors = raw.get("book_mirrors", [])
    scihub_mirrors = raw.get("scihub_mirrors", [])
    if not isinstance(book_mirrors, list):
        book_mirrors = list(DEFAULT_CONFIG["book_mirrors"])
    if not isinstance(scihub_mirrors, list):
        scihub_mirrors = list(DEFAULT_CONFIG["scihub_mirrors"])

    return {
        "book_mirrors": [str(u).strip() for u in book_mirrors if isinstance(u, str) and u.strip()],
        "scihub_mirrors": [str(u).strip() for u in scihub_mirrors if isinstance(u, str) and u.strip()],
    }


def validate_mirror_list(urls: List[str], field_label: str) -> List[str]:
    """Ayna URL şablonlarının güvenli http/https adresleri olduğunu doğrular."""
    cleaned: List[str] = []
    for raw_url in urls:
        url = raw_url.strip()
        if not url:
            continue
        if not (url.startswith("http://") or url.startswith("https://")):
            raise HTTPException(
                status_code=400,
                detail=f"{field_label} içindeki her adres 'http://' veya 'https://' ile başlamalıdır: {url}",
            )
        cleaned.append(url)
    return cleaned


def save_config(data: Dict[str, List[str]]) -> None:
    """config.json dosyasını atomik olarak yazar."""
    tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp_path, CONFIG_PATH)


def get_readonly_db() -> sqlite3.Connection:
    """books.db veritabanına salt okunur bağlantı açar."""
    if not DB_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail=(
                "Yerel kitap veritabanı (books.db) henüz oluşturulmamış. "
                "Test için 'python import_libgen.py --sample' veya kendi SQL dump dosyanız için "
                "'python import_libgen.py' komutunu çalıştırın."
            ),
        )
    # Windows ve Linux uyumlu SQLite URI oluştur
    uri_path = quote(DB_PATH.resolve().as_posix(), safe="/:")
    conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def build_fts_query(raw_query: str) -> str:
    """
    Kullanıcı girdisini FTS5 söz dizimi hatasına yol açmayacak güvenli
    önek (prefix) arama ifadesine dönüştürür.
    """
    tokens = TOKEN_RE.findall(raw_query.strip())
    if not tokens:
        return ""
    # Her terimi çift tırnak içinde prefix aramasına çevir: "terim"*
    # (Maksimum 16 terim ile gereksiz karmaşıklığı önle)
    safe_terms = [f'"{tok.replace(chr(34), "")}"*' for tok in tokens[:16] if tok]
    return " ".join(safe_terms)


DOI_EXTRACT_RE = re.compile(r"(10\.\d{4,9}/[^\s\"<>]+)", re.IGNORECASE)


def normalize_doi(raw_doi: Optional[str]) -> Optional[str]:
    """OpenAlex DOI URL'sinden (https://doi.org/10.xxxx/...) yalnızca saf DOI kodunu (10.xxxx/...) ayıklar."""
    if not raw_doi:
        return None
    doi = str(raw_doi).strip()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "https://www.doi.org/",
        "http://www.doi.org/",
        "doi:",
    ):
        if doi.lower().startswith(prefix):
            doi = doi[len(prefix):].strip()
            break
    match = DOI_EXTRACT_RE.search(doi)
    if match:
        return match.group(1).rstrip(".,;)")
    return doi or None


def extract_oa_pdf_url(work: Dict[str, Any]) -> Optional[str]:
    """OpenAlex sonucundan mevcut en iyi Açık Erişim PDF/tam metin linkini seçer."""
    best_oa = work.get("best_oa_location") or {}
    if isinstance(best_oa, dict):
        if best_oa.get("pdf_url"):
            return str(best_oa["pdf_url"]).strip()

    primary_loc = work.get("primary_location") or {}
    if isinstance(primary_loc, dict) and primary_loc.get("pdf_url"):
        return str(primary_loc["pdf_url"]).strip()

    open_access = work.get("open_access") or {}
    if isinstance(open_access, dict) and open_access.get("oa_url"):
        return str(open_access["oa_url"]).strip()

    if isinstance(best_oa, dict) and best_oa.get("landing_page_url"):
        return str(best_oa["landing_page_url"]).strip()

    return None


@app.get("/api/stats")
def get_stats() -> Dict[str, Any]:
    """Veritabanındaki toplam kitap sayısını ve mevcut filtre seçeneklerini döndürür."""
    if not DB_PATH.exists():
        _stats_cache["key"] = None
        _stats_cache["data"] = None
        return {
            "db_exists": False,
            "total_books": 0,
            "db_size": "0 B",
            "extensions": [],
            "languages": [],
        }

    stat = DB_PATH.stat()
    cache_key = (stat.st_mtime_ns, stat.st_size)
    if _stats_cache["key"] == cache_key and _stats_cache["data"] is not None:
        return _stats_cache["data"]

    try:
        conn = get_readonly_db()
    except HTTPException:
        return {
            "db_exists": False,
            "total_books": 0,
            "db_size": "0 B",
            "extensions": [],
            "languages": [],
        }

    try:
        total_row = conn.execute("SELECT COUNT(*) AS cnt FROM books").fetchone()
        total_books = int(total_row["cnt"]) if total_row else 0

        ext_rows = conn.execute(
            "SELECT extension, COUNT(*) AS cnt FROM books "
            "WHERE extension != '' GROUP BY extension ORDER BY cnt DESC LIMIT 20"
        ).fetchall()
        lang_rows = conn.execute(
            "SELECT language, COUNT(*) AS cnt FROM books "
            "WHERE language != '' GROUP BY language ORDER BY cnt DESC LIMIT 40"
        ).fetchall()

        result = {
            "db_exists": True,
            "total_books": total_books,
            "db_size": format_bytes(stat.st_size),
            "extensions": [row["extension"] for row in ext_rows],
            "languages": [row["language"] for row in lang_rows],
        }
        _stats_cache["key"] = cache_key
        _stats_cache["data"] = result
        return result
    except sqlite3.Error as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Veritabanı okunurken hata oluştu: {exc}",
        ) from exc
    finally:
        conn.close()


@app.get("/api/config")
def api_get_config() -> Dict[str, List[str]]:
    """config.json içindeki ayna ayarlarını döndürür."""
    return load_config()


async def _probe_single_mirror(client: httpx.AsyncClient, template: str) -> Dict[str, Any]:
    """Tek bir ayna şablonunun ana sayfasına hafif HEAD/GET isteği atıp erişilebilirliğini test eder."""
    sample_url = (
        template.replace("{md5}", "00000000000000000000000000000000")
        .replace("{doi}", "10.0000/test")
        .replace("{cid}", "cid")
    )
    parsed = urlparse(sample_url)
    host = parsed.netloc or template
    origin = f"{parsed.scheme}://{parsed.netloc}/" if parsed.scheme and parsed.netloc else template

    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {
            "template": template,
            "host": host,
            "origin": origin,
            "ok": False,
            "status_code": None,
            "latency_ms": 0.0,
            "message": "Geçersiz URL",
        }

    t0 = time.perf_counter()
    try:
        resp = await client.head(origin)
        if resp.status_code in (403, 405, 501):
            resp = await client.get(origin)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        is_ok = 200 <= resp.status_code < 400
        return {
            "template": template,
            "host": host,
            "origin": origin,
            "ok": is_ok,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "message": (
                f"Aktif (HTTP {resp.status_code} · {int(latency_ms)} ms)"
                if is_ok
                else f"Erişilemiyor (HTTP {resp.status_code})"
            ),
        }
    except httpx.TimeoutException:
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "template": template,
            "host": host,
            "origin": origin,
            "ok": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "message": "Erişilemiyor (Zaman aşımı)",
        }
    except httpx.ConnectError as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        err_text = str(exc).lower()
        reason = "SSL Sertifika Hatası" if "ssl" in err_text or "certificate" in err_text else "Bağlantı Hatası"
        return {
            "template": template,
            "host": host,
            "origin": origin,
            "ok": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "message": f"Erişilemiyor ({reason})",
        }
    except httpx.RequestError:
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "template": template,
            "host": host,
            "origin": origin,
            "ok": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "message": "Erişilemiyor (Ağ hatası)",
        }


@app.get("/api/mirrors/check")
async def check_mirrors() -> Dict[str, Any]:
    """config.json içindeki ayna alan adlarını 5 sn zaman aşımıyla paralel olarak test eder."""
    cfg = load_config()
    book_list = cfg.get("book_mirrors", [])
    scihub_list = cfg.get("scihub_mirrors", [])

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LocalMetaSearch/1.0",
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    }
    async with httpx.AsyncClient(timeout=5.0, follow_redirects=True, headers=headers) as client:
        book_results, scihub_results = await asyncio.gather(
            asyncio.gather(*(_probe_single_mirror(client, tpl) for tpl in book_list)),
            asyncio.gather(*(_probe_single_mirror(client, tpl) for tpl in scihub_list)),
        )

    return {
        "book_mirrors": list(book_results),
        "scihub_mirrors": list(scihub_results),
    }


@app.post("/api/config")
def api_update_config(payload: MirrorConfig) -> Dict[str, Any]:
    """config.json içindeki ayna ayarlarını doğrular ve kaydeder."""
    validated = {
        "book_mirrors": validate_mirror_list(payload.book_mirrors, "Kitap Aynaları"),
        "scihub_mirrors": validate_mirror_list(payload.scihub_mirrors, "Sci-Hub Aynaları"),
    }
    try:
        save_config(validated)
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"config.json kaydedilemedi: {exc}",
        ) from exc
    return {"status": "ok", "config": validated}


def parse_optional_year(raw: Optional[str], field_name: str) -> Optional[int]:
    """Boş veya sayısal yıl parametresini güvenli biçimde tamsayıya çevirir."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        val = int(cleaned)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Geçersiz {field_name} değeri: '{cleaned}'. Sayısal bir yıl girin (örn: 2015).",
        ) from exc
    if val < 0 or val > 2100:
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} değeri 0 ile 2100 arasında olmalıdır.",
        )
    return val


def build_language_clause(lang_clean: str) -> tuple[str, List[Any]]:
    """Dil filtresi için esnek, büyük/küçük harf ve kısaltma uyumlu parametreli WHERE koşulu üretir."""
    key = lang_clean.lower()
    if key in LANGUAGE_FILTER_MAP:
        like_patterns, exact_codes = LANGUAGE_FILTER_MAP[key]
        parts: List[str] = []
        params: List[Any] = []
        for pat in like_patterns:
            parts.append("b.language LIKE ?")
            params.append(pat)
        for code in exact_codes:
            parts.append("b.language = ? COLLATE NOCASE")
            params.append(code)
        return "(" + " OR ".join(parts) + ")", params
    return "b.language LIKE ?", [f"%{lang_clean}%"]


def build_order_by(sort_key: str, use_fts: bool) -> str:
    """Beyaz listedeki sıralama seçeneğine göre güvenli ORDER BY ifadesi döndürür."""
    if sort_key == "year_desc":
        return f"({VALID_YEAR_SQL}) DESC, b.id DESC"
    if sort_key == "year_asc":
        return f"CASE WHEN ({VALID_YEAR_SQL}) > 0 THEN 0 ELSE 1 END ASC, ({VALID_YEAR_SQL}) ASC, b.id ASC"
    if sort_key == "size_desc":
        return f"({SIZE_BYTES_SQL}) DESC, b.id ASC"
    if sort_key == "size_asc":
        return f"CASE WHEN ({SIZE_BYTES_SQL}) > 0 THEN 0 ELSE 1 END ASC, ({SIZE_BYTES_SQL}) ASC, b.id ASC"
    if use_fts:
        return "bm25(books_fts), b.id ASC"
    return "b.id ASC"


@app.get("/api/books/search")
def search_books(
    q: str = Query(default="", max_length=300),
    ext: str = Query(default="", max_length=32),
    lang: str = Query(default="", max_length=64),
    year_from: Optional[str] = Query(default=None, max_length=10),
    year_to: Optional[str] = Query(default=None, max_length=10),
    sort: str = Query(default="relevance", max_length=32),
    page: int = Query(default=1, ge=1, le=10000),
) -> Dict[str, Any]:
    """
    SQLite FTS5 üzerinden parametreli sorgularla gelişmiş kitap araması yapar.
    Format, dil, yayın yılı aralığı filtreleme ve çoklu sıralama seçeneklerini destekler.
    """
    t0 = time.perf_counter()
    year_min = parse_optional_year(year_from, "year_from")
    year_max = parse_optional_year(year_to, "year_to")
    sort_clean = sort.strip().lower()
    if sort_clean not in ALLOWED_SORTS:
        sort_clean = "relevance"

    conn = get_readonly_db()
    try:
        q_clean = q.strip()
        ext_clean = ext.strip().lower()
        lang_clean = lang.strip()
        offset = (page - 1) * PER_PAGE

        where_clauses: List[str] = []
        params: List[Any] = []

        if ext_clean and ext_clean not in ("all", "tümü", "tumu"):
            where_clauses.append("b.extension = ?")
            params.append(ext_clean)

        if lang_clean and lang_clean.lower() not in ("all", "tümü", "tumu"):
            lang_sql, lang_params = build_language_clause(lang_clean)
            where_clauses.append(lang_sql)
            params.extend(lang_params)

        if year_min is not None:
            where_clauses.append(f"({VALID_YEAR_SQL}) >= ?")
            params.append(year_min)

        if year_max is not None:
            where_clauses.append(f"({VALID_YEAR_SQL}) > 0 AND ({VALID_YEAR_SQL}) <= ?")
            params.append(year_max)

        # Doğrudan 32 karakterlik MD5 ile arama desteği
        if q_clean and MD5_RE.match(q_clean):
            where_clauses.append("b.md5 = ?")
            params.append(q_clean.lower())
            where_sql = "WHERE " + " AND ".join(where_clauses)
            order_sql = build_order_by(sort_clean, use_fts=False)

            count_sql = f"SELECT COUNT(*) AS cnt FROM books b {where_sql}"
            total = int(conn.execute(count_sql, params).fetchone()["cnt"])

            data_sql = (
                "SELECT b.id, b.title, b.author, b.year, b.language, "
                "b.extension, b.filesize, b.md5 "
                f"FROM books b {where_sql} "
                f"ORDER BY {order_sql} LIMIT ? OFFSET ?"
            )
            rows = conn.execute(data_sql, [*params, PER_PAGE, offset]).fetchall()

        elif q_clean:
            fts_query = build_fts_query(q_clean)
            if not fts_query:
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
                return {
                    "items": [],
                    "total": 0,
                    "page": page,
                    "per_page": PER_PAGE,
                    "total_pages": 0,
                    "query": q_clean,
                    "sort": sort_clean,
                    "elapsed_ms": elapsed_ms,
                }

            fts_where = ["books_fts MATCH ?"] + where_clauses
            fts_params: List[Any] = [fts_query] + params
            where_sql = "WHERE " + " AND ".join(fts_where)
            order_sql = build_order_by(sort_clean, use_fts=True)

            count_sql = (
                "SELECT COUNT(*) AS cnt "
                "FROM books_fts "
                "JOIN books b ON b.id = books_fts.rowid "
                f"{where_sql}"
            )
            total = int(conn.execute(count_sql, fts_params).fetchone()["cnt"])

            data_sql = (
                "SELECT b.id, b.title, b.author, b.year, b.language, "
                "b.extension, b.filesize, b.md5 "
                "FROM books_fts "
                "JOIN books b ON b.id = books_fts.rowid "
                f"{where_sql} "
                f"ORDER BY {order_sql} "
                "LIMIT ? OFFSET ?"
            )
            rows = conn.execute(data_sql, [*fts_params, PER_PAGE, offset]).fetchall()

        else:
            # Arama boşsa mevcut filtrelere göre kitapları listele
            where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            order_sql = build_order_by(sort_clean, use_fts=False)

            count_sql = f"SELECT COUNT(*) AS cnt FROM books b {where_sql}"
            total = int(conn.execute(count_sql, params).fetchone()["cnt"])

            data_sql = (
                "SELECT b.id, b.title, b.author, b.year, b.language, "
                "b.extension, b.filesize, b.md5 "
                f"FROM books b {where_sql} "
                f"ORDER BY {order_sql} LIMIT ? OFFSET ?"
            )
            rows = conn.execute(data_sql, [*params, PER_PAGE, offset]).fetchall()

        items = [
            {
                "id": row["id"],
                "title": row["title"],
                "author": row["author"],
                "year": row["year"],
                "language": row["language"],
                "extension": row["extension"],
                "filesize": row["filesize"],
                "md5": row["md5"],
            }
            for row in rows
        ]

        total_pages = math.ceil(total / PER_PAGE) if total > 0 else 0
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        return {
            "items": items,
            "total": total,
            "page": page,
            "per_page": PER_PAGE,
            "total_pages": total_pages,
            "query": q_clean,
            "sort": sort_clean,
            "elapsed_ms": elapsed_ms,
        }
    except sqlite3.OperationalError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Veritabanı sorgu hatası (books.db yapısını kontrol edin): {exc}",
        ) from exc
    except sqlite3.Error as exc:
        raise HTTPException(
            status_code=500,
            detail=f"SQLite hatası: {exc}",
        ) from exc
    finally:
        conn.close()


@app.get("/api/papers/search")
async def search_papers(
    q: str = Query(default="", max_length=300),
    page: int = Query(default=1, ge=1, le=400),
) -> Dict[str, Any]:
    """
    OpenAlex API (https://api.openalex.org/works) üzerinden canlı akademik makale araması yapar.
    """
    q_clean = q.strip()
    if not q_clean:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "per_page": PER_PAGE,
            "total_pages": 0,
            "query": "",
            "elapsed_ms": 0.0,
        }

    t0 = time.perf_counter()
    params = {
        "search": q_clean,
        "page": page,
        "per-page": PER_PAGE,
        "select": (
            "id,title,display_name,publication_year,doi,"
            "authorships,open_access,best_oa_location,primary_location,cited_by_count"
        ),
    }

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.get(OPENALEX_WORKS_URL, params=params, headers=OPENALEX_HEADERS)
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail="OpenAlex API yanıt vermedi (zaman aşımı). Lütfen biraz sonra tekrar deneyin.",
        ) from exc
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail="OpenAlex API'ye bağlanılamadı. İnternet bağlantınızı kontrol edin.",
        ) from exc

    if resp.status_code == 429:
        raise HTTPException(
            status_code=429,
            detail="OpenAlex API istek sınırına ulaşıldı. Kısa bir süre bekleyip tekrar deneyin.",
        )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"OpenAlex API beklenmeyen bir yanıt döndürdü (HTTP {resp.status_code}).",
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=502,
            detail="OpenAlex API yanıtı JSON olarak çözümlenemedi.",
        ) from exc

    meta = payload.get("meta") or {}
    total = int(meta.get("count") or 0)
    # OpenAlex derin sayfalama sınırı (max 10.000 sonuç = 400 sayfa)
    capped_total = min(total, 10_000)
    total_pages = math.ceil(capped_total / PER_PAGE) if capped_total > 0 else 0

    results = payload.get("results") or []
    items: List[Dict[str, Any]] = []
    for work in results:
        if not isinstance(work, dict):
            continue

        title = work.get("display_name") or work.get("title") or "Başlıksız Makale"
        authorships = work.get("authorships") or []
        all_authors: List[str] = []
        for auth in authorships:
            if not isinstance(auth, dict):
                continue
            author_obj = auth.get("author") or {}
            name = author_obj.get("display_name") if isinstance(author_obj, dict) else None
            if name:
                all_authors.append(str(name))

        doi = normalize_doi(work.get("doi"))
        oa_pdf_url = extract_oa_pdf_url(work)
        primary_loc = work.get("primary_location") or {}
        source_obj = primary_loc.get("source") if isinstance(primary_loc, dict) else None
        venue = source_obj.get("display_name") if isinstance(source_obj, dict) else None

        items.append(
            {
                "id": work.get("id") or "",
                "title": str(title),
                "authors": all_authors[:6],
                "authors_total": len(all_authors),
                "year": work.get("publication_year"),
                "doi": doi,
                "doi_url": f"https://doi.org/{doi}" if doi else None,
                "oa_pdf_url": oa_pdf_url,
                "venue": venue,
                "cited_by_count": int(work.get("cited_by_count") or 0),
            }
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": PER_PAGE,
        "total_pages": total_pages,
        "query": q_clean,
        "elapsed_ms": elapsed_ms,
    }


# Statik dosyaları sun
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Arayüz dosyası (static/index.html) bulunamadı.")
    return FileResponse(str(index_file))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=False)
