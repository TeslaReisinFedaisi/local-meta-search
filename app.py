#!/usr/bin/env python3
"""
Yerel Mini Kitap ve Makale Arama Motoru - FastAPI Backend
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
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
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "books.db"
CONFIG_PATH = BASE_DIR / "config.json"
STATIC_DIR = BASE_DIR / "static"

PER_PAGE = 25
OPENALEX_WORKS_URL = "https://api.openalex.org/works"
GUTENDEX_BOOKS_URL = "https://gutendex.com/books/"
ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
SLUM_STATUS_URL = "https://open-slum.org/status.json"
LIVE_API_TIMEOUT = 4.0
SLUM_SYNC_COOLDOWN = 300.0  # Otomatik senkronizasyon için 5 dk soğuma süresi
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
        "https://annas-archive.li/md5/{md5}",
        "https://annas-archive.org/md5/{md5}",
    ],
    "zlib_mirrors": [
        "https://annas-archive.org/md5/{md5}",
        "https://z-library.sk/s/{md5}",
        "https://singlelogin.re/s/{md5}",
    ],
    "scihub_mirrors": [
        "https://sci-hub.se/{doi}",
        "https://sci-hub.st/{doi}",
        "https://sci-hub.ru/{doi}",
        "https://annas-archive.li/scidb/{doi}",
        "https://annas-archive.org/scidb/{doi}",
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
ALLOWED_SOURCES = {"all", "libgen_nonfiction", "libgen_fiction", "zlibrary", "gutenberg", "archive"}

ISO_TO_LANG = {
    "en": "English",
    "tr": "Turkish",
    "de": "German",
    "fr": "French",
    "ru": "Russian",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "ar": "Arabic",
    "zh": "Chinese",
    "nl": "Dutch",
    "pl": "Polish",
    "la": "Latin",
    "el": "Greek",
}

LANG_TO_ISO = {
    "english": "en",
    "en": "en",
    "turkish": "tr",
    "tr": "tr",
    "türkçe": "tr",
    "turkce": "tr",
    "german": "de",
    "de": "de",
    "french": "fr",
    "fr": "fr",
    "russian": "ru",
    "ru": "ru",
    "spanish": "es",
    "es": "es",
    "italian": "it",
    "it": "it",
    "portuguese": "pt",
    "arabic": "ar",
    "chinese": "zh",
}

ARCHIVE_LUCENE_SPECIAL_RE = re.compile(r'[+\-&|!(){}\[\]^"~*?:\\/]')

# /api/stats için dosya (mtime, size) tabanlı hafif bellek önbelleği
_stats_cache: Dict[str, Any] = {"key": None, "data": None}

# Akıllı ayna yönlendirmesi için 10 dakikalık (600 sn) sağlık önbelleği
MIRROR_CACHE_TTL = 600.0
_mirror_health_cache: Dict[str, Any] = {
    "checked_at": 0.0,
    "book_mirrors": [],
    "zlib_mirrors": [],
    "scihub_mirrors": [],
}

# Open SLUM otomatik/manuel senkronizasyon durumu
_slum_sync_state: Dict[str, Any] = {
    "last_attempt_mono": 0.0,
    "last_synced_at": None,
    "slum_generated_at": None,
    "counts": {},
    "last_error": None,
}


class MirrorConfig(BaseModel):
    book_mirrors: List[str] = Field(default_factory=list)
    zlib_mirrors: List[str] = Field(default_factory=list)
    scihub_mirrors: List[str] = Field(default_factory=list)


# Masaüstü başlatıcı (launch_app.pyw) için tarayıcı kapandığında otomatik kapanma yönetimi
AUTO_SHUTDOWN_GRACE_SEC = 4.0
STARTUP_WATCHDOG_SEC = 60.0
_lifecycle_state: Dict[str, Any] = {
    "clients": 0,
    "ever_connected": False,
    "shutdown_task": None,
}


def _auto_shutdown_enabled() -> bool:
    return os.environ.get("LMS_AUTO_SHUTDOWN", "").strip() == "1"


def _trigger_process_shutdown() -> None:
    """Uvicorn sunucusunu temiz biçimde durdurur ve arka planda süreç kalmamasını garantiler."""
    srv = getattr(app.state, "uvicorn_server", None)
    if srv is not None:
        srv.should_exit = True

    def _hard_exit() -> None:
        os._exit(0)

    # Açık HTTP keep-alive bağlantısı kalsa bile 2 sn içinde süreci tamamen sonlandır
    try:
        loop = asyncio.get_running_loop()
        loop.call_later(2.0, _hard_exit)
    except RuntimeError:
        _hard_exit()


async def _delayed_shutdown(delay: float, require_no_clients: bool = True) -> None:
    try:
        await asyncio.sleep(delay)
        if not require_no_clients or _lifecycle_state["clients"] <= 0:
            print("[LIFECYCLE] Aktif tarayıcı sekmesi kalmadı — yerel sunucu kapatılıyor...")
            _trigger_process_shutdown()
    except asyncio.CancelledError:
        return


def _schedule_shutdown(delay: float) -> None:
    prev = _lifecycle_state.get("shutdown_task")
    if prev is not None and not prev.done():
        prev.cancel()
    _lifecycle_state["shutdown_task"] = asyncio.create_task(_delayed_shutdown(delay))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Sunucu her açıldığında Open SLUM üzerinden aynaları bir kez otomatik günceller."""
    watchdog_task = None
    if _auto_shutdown_enabled():
        async def _startup_watchdog() -> None:
            try:
                await asyncio.sleep(STARTUP_WATCHDOG_SEC)
                if not _lifecycle_state["ever_connected"] and _lifecycle_state["clients"] <= 0:
                    print("[LIFECYCLE] Tarayıcı bağlanmadı (60 sn) — sunucu kapatılıyor...")
                    _trigger_process_shutdown()
            except asyncio.CancelledError:
                return

        watchdog_task = asyncio.create_task(_startup_watchdog())

    try:
        res = await sync_mirrors_from_slum(force=True, timeout=6.0)
        if res.get("synced"):
            print(
                f"[SLUM] Başlangıç ayna senkronizasyonu tamamlandı: {res.get('counts')} "
                f"(kaynak: {res.get('slum_generated_at')})"
            )
    except Exception as exc:
        print(f"[SLUM] Başlangıç senkronizasyonu atlandı (mevcut config.json korundu): {exc}")
    yield
    if watchdog_task is not None and not watchdog_task.done():
        watchdog_task.cancel()


app = FastAPI(
    title="Yerel Mini Kitap ve Makale Arama Motoru",
    description="SQLite FTS5 yerel kitap araması ve OpenAlex canlı akademik makale araması.",
    version="2.2.0",
    lifespan=lifespan,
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
            "zlib_mirrors": list(DEFAULT_CONFIG["zlib_mirrors"]),
            "scihub_mirrors": list(DEFAULT_CONFIG["scihub_mirrors"]),
        }

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {
            "book_mirrors": list(DEFAULT_CONFIG["book_mirrors"]),
            "zlib_mirrors": list(DEFAULT_CONFIG["zlib_mirrors"]),
            "scihub_mirrors": list(DEFAULT_CONFIG["scihub_mirrors"]),
        }

    book_mirrors = raw.get("book_mirrors", [])
    zlib_mirrors = raw.get("zlib_mirrors", DEFAULT_CONFIG["zlib_mirrors"])
    scihub_mirrors = raw.get("scihub_mirrors", [])
    if not isinstance(book_mirrors, list):
        book_mirrors = list(DEFAULT_CONFIG["book_mirrors"])
    if not isinstance(zlib_mirrors, list):
        zlib_mirrors = list(DEFAULT_CONFIG["zlib_mirrors"])
    if not isinstance(scihub_mirrors, list):
        scihub_mirrors = list(DEFAULT_CONFIG["scihub_mirrors"])

    return {
        "book_mirrors": [str(u).strip() for u in book_mirrors if isinstance(u, str) and u.strip()],
        "zlib_mirrors": [str(u).strip() for u in zlib_mirrors if isinstance(u, str) and u.strip()],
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


def db_has_source_column(conn: sqlite3.Connection) -> bool:
    """books tablosunda source sütununun bulunup bulunmadığını kontrol eder."""
    cols = {row[1].lower() for row in conn.execute("PRAGMA table_info(books)").fetchall()}
    return "source" in cols


def _first_str(value: Any, default: str = "") -> str:
    """Dize veya liste biçimindeki API alanından tekil metin çıkarır."""
    if value is None:
        return default
    if isinstance(value, list):
        cleaned = [str(v).strip() for v in value if v is not None and str(v).strip()]
        return ", ".join(cleaned[:3]) if cleaned else default
    text = str(value).strip()
    return text or default


async def fetch_gutendex_books(
    q: str,
    ext: str = "",
    lang: str = "",
    limit: int = 5,
    page: int = 1,
) -> Dict[str, Any]:
    """
    Gutendex (Project Gutenberg) API'sinden canlı açık erişim kitapları çeker.
    4 saniye zaman aşımı uygular; hata durumunda yerel aramayı engellemeden boş döner.
    """
    q_clean = q.strip()
    if not q_clean:
        return {"items": [], "total": 0}

    # Format filtresi epub/pdf dışında bir değerse Gutenberg'de eşleşme olmaz
    if ext and ext not in ("all", "tümü", "tumu", "epub", "pdf"):
        return {"items": [], "total": 0}

    params: Dict[str, Any] = {"search": q_clean}
    if page > 1:
        params["page"] = page
    if lang and lang.lower() not in ("all", "tümü", "tumu"):
        iso = LANG_TO_ISO.get(lang.lower())
        if iso:
            params["languages"] = iso

    try:
        async with httpx.AsyncClient(
            timeout=LIVE_API_TIMEOUT,
            follow_redirects=True,
            headers=OPENALEX_HEADERS,
        ) as client:
            resp = await client.get(GUTENDEX_BOOKS_URL, params=params)
        if resp.status_code != 200:
            return {"items": [], "total": 0}
        payload = resp.json()
    except Exception:
        return {"items": [], "total": 0}

    total = int(payload.get("count") or 0)
    results = payload.get("results") or []
    items: List[Dict[str, Any]] = []

    for book in results:
        if len(items) >= limit:
            break
        if not isinstance(book, dict):
            continue

        book_id = book.get("id")
        title = str(book.get("title") or "").strip()
        if not title:
            continue

        authors_raw = book.get("authors") or []
        author_names = [
            str(a.get("name")).strip()
            for a in authors_raw
            if isinstance(a, dict) and a.get("name")
        ]
        author = ", ".join(author_names[:3]) if author_names else "Bilinmeyen Yazar"

        langs_raw = book.get("languages") or []
        lang_labels = [ISO_TO_LANG.get(str(c).lower(), str(c).upper()) for c in langs_raw if c]
        language = ", ".join(lang_labels[:2]) if lang_labels else "English"

        formats = book.get("formats") or {}
        epub_url = None
        pdf_url = None
        html_url = None
        if isinstance(formats, dict):
            for mime, url in formats.items():
                if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                    continue
                mime_l = mime.lower()
                if "application/epub+zip" in mime_l and not epub_url:
                    epub_url = url
                elif "application/pdf" in mime_l and not pdf_url:
                    pdf_url = url
                elif "text/html" in mime_l and not html_url:
                    html_url = url

        # İstenen format filtresine göre kontrol et
        if ext == "epub" and not epub_url:
            continue
        if ext == "pdf" and not pdf_url:
            continue

        extra_links: List[Dict[str, str]] = []
        if epub_url:
            extra_links.append({"label": "EPUB İndir", "url": epub_url})
        if pdf_url:
            extra_links.append({"label": "PDF İndir", "url": pdf_url})
        if html_url:
            extra_links.append({"label": "Çevrimiçi Oku", "url": html_url})

        fallback_url = f"https://www.gutenberg.org/ebooks/{book_id}" if book_id else None
        if ext == "pdf" and pdf_url:
            chosen_ext, direct_url = "pdf", pdf_url
        elif epub_url:
            chosen_ext, direct_url = "epub", epub_url
        elif pdf_url:
            chosen_ext, direct_url = "pdf", pdf_url
        else:
            chosen_ext, direct_url = "html", html_url or fallback_url

        if not direct_url:
            continue

        items.append(
            {
                "id": f"gutenberg-{book_id}",
                "title": title,
                "author": author,
                "year": "",
                "language": language,
                "extension": chosen_ext,
                "filesize": "Açık Erişim",
                "md5": "",
                "source": "gutenberg",
                "direct_url": direct_url,
                "extra_links": extra_links,
            }
        )

    return {"items": items, "total": total}


async def fetch_internet_archive_books(
    q: str,
    lang: str = "",
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    limit: int = 10,
    page: int = 1,
) -> Dict[str, Any]:
    """
    Internet Archive Advanced Search API üzerinden canlı metin/kitap araması yapar.
    4 saniye zaman aşımı uygular; hata durumunda yerel aramayı engellemeden boş döner.
    """
    q_clean = ARCHIVE_LUCENE_SPECIAL_RE.sub(" ", q.strip()).strip()
    if not q_clean:
        return {"items": [], "total": 0}

    query_parts = [f"title:({q_clean})", "mediatype:(texts)"]
    if lang and lang.lower() not in ("all", "tümü", "tumu"):
        safe_lang = ARCHIVE_LUCENE_SPECIAL_RE.sub("", lang.strip())
        if safe_lang:
            query_parts.append(f"language:({safe_lang})")
    if year_from is not None or year_to is not None:
        y_start = year_from if year_from is not None else 1000
        y_end = year_to if year_to is not None else 2100
        query_parts.append(f"year:[{y_start} TO {y_end}]")

    params: List[tuple[str, Any]] = [
        ("q", " AND ".join(query_parts)),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "creator"),
        ("fl[]", "year"),
        ("fl[]", "language"),
        ("rows", str(limit)),
        ("page", str(page)),
        ("output", "json"),
    ]

    try:
        async with httpx.AsyncClient(
            timeout=LIVE_API_TIMEOUT,
            follow_redirects=True,
            headers=OPENALEX_HEADERS,
        ) as client:
            resp = await client.get(ARCHIVE_SEARCH_URL, params=params)
        if resp.status_code != 200:
            return {"items": [], "total": 0}
        payload = resp.json()
    except Exception:
        return {"items": [], "total": 0}

    response_obj = payload.get("response") or {}
    total = int(response_obj.get("numFound") or 0)
    docs = response_obj.get("docs") or []

    items: List[Dict[str, Any]] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        identifier = str(doc.get("identifier") or "").strip()
        title = _first_str(doc.get("title"))
        if not identifier or not title:
            continue

        author = _first_str(doc.get("creator"), "Bilinmeyen Yazar")
        year = _first_str(doc.get("year"))
        language = _first_str(doc.get("language"), "Bilinmiyor")
        details_url = f"https://archive.org/details/{quote(identifier, safe='-_')}"

        items.append(
            {
                "id": f"archive-{identifier}",
                "title": title,
                "author": author,
                "year": year,
                "language": language,
                "extension": "web",
                "filesize": "Çevrimiçi / PDF",
                "md5": "",
                "source": "archive",
                "direct_url": details_url,
                "extra_links": [{"label": "Archive.org'da Oku / İndir", "url": details_url}],
            }
        )

    return {"items": items, "total": total}


@app.get("/api/stats")
def get_stats() -> Dict[str, Any]:
    """Veritabanındaki toplam kitap sayısını, kaynak dağılımını ve mevcut filtre seçeneklerini döndürür."""
    if not DB_PATH.exists():
        _stats_cache["key"] = None
        _stats_cache["data"] = None
        return {
            "db_exists": False,
            "total_books": 0,
            "db_size": "0 B",
            "extensions": [],
            "languages": [],
            "sources": {},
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
            "sources": {},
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

        sources: Dict[str, int] = {}
        if db_has_source_column(conn):
            src_rows = conn.execute(
                "SELECT source, COUNT(*) AS cnt FROM books GROUP BY source"
            ).fetchall()
            sources = {str(r["source"]): int(r["cnt"]) for r in src_rows}
        else:
            sources = {"libgen_nonfiction": total_books}

        result = {
            "db_exists": True,
            "total_books": total_books,
            "db_size": format_bytes(stat.st_size),
            "extensions": [row["extension"] for row in ext_rows],
            "languages": [row["language"] for row in lang_rows],
            "sources": sources,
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


def _get_sample_md5() -> str:
    """Ayna şablon testi için books.db'den gerçek bir MD5 alır (yoksa örnek hex döner)."""
    fallback = "7b2a4d53fde834e801c26a2bab7e0240"
    if not DB_PATH.exists():
        return fallback
    try:
        conn = get_readonly_db()
        try:
            row = conn.execute("SELECT md5 FROM books WHERE LENGTH(md5) = 32 LIMIT 1").fetchone()
            return str(row["md5"]).lower() if row and row["md5"] else fallback
        finally:
            conn.close()
    except Exception:
        return fallback


async def _probe_single_mirror(
    client: httpx.AsyncClient,
    template: str,
    sample_md5: str = "7b2a4d53fde834e801c26a2bab7e0240",
) -> Dict[str, Any]:
    """
    Tek bir ayna şablonunun gerçek indirme yolunu (örnek MD5/DOI yerleştirerek)
    hafif HEAD/GET isteğiyle test eder. Yalnızca ana sayfaya (/) bakmaz;
    böylece /ads.php veya /{doi} yolu 404 veren sahte/park edilmiş siteleri yakalar.
    """
    test_url = (
        template.replace("{md5}", sample_md5)
        .replace("{doi}", "10.1038/nature12373")
        .replace("{cid}", "bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi")
    )
    parsed = urlparse(test_url)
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
        resp = await client.head(test_url)
        if resp.status_code in (403, 405, 501):
            resp = await client.get(test_url)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        is_ok = 200 <= resp.status_code < 400
        if is_ok:
            msg = f"Aktif (HTTP {resp.status_code} · {int(latency_ms)} ms)"
        elif resp.status_code == 404:
            msg = "Erişilemiyor (HTTP 404 — Geçersiz indirme yolu)"
        else:
            msg = f"Erişilemiyor (HTTP {resp.status_code})"
        return {
            "template": template,
            "host": host,
            "origin": origin,
            "ok": is_ok,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "message": msg,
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


async def _refresh_mirror_health_cache(cfg: Optional[Dict[str, List[str]]] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Tüm aynaları paralel test eder ve 10 dakikalık önbelleği günceller."""
    active_cfg = cfg if cfg is not None else load_config()
    book_list = active_cfg.get("book_mirrors", [])
    zlib_list = active_cfg.get("zlib_mirrors", [])
    scihub_list = active_cfg.get("scihub_mirrors", [])

    sample_md5 = _get_sample_md5()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LocalMetaSearch/1.0",
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    }
    async with httpx.AsyncClient(timeout=5.0, follow_redirects=True, headers=headers) as client:
        book_results, zlib_results, scihub_results = await asyncio.gather(
            asyncio.gather(*(_probe_single_mirror(client, tpl, sample_md5) for tpl in book_list)),
            asyncio.gather(*(_probe_single_mirror(client, tpl, sample_md5) for tpl in zlib_list)),
            asyncio.gather(*(_probe_single_mirror(client, tpl, sample_md5) for tpl in scihub_list)),
        )

    _mirror_health_cache["checked_at"] = time.monotonic()
    _mirror_health_cache["book_mirrors"] = list(book_results)
    _mirror_health_cache["zlib_mirrors"] = list(zlib_results)
    _mirror_health_cache["scihub_mirrors"] = list(scihub_results)
    return {
        "book_mirrors": list(book_results),
        "zlib_mirrors": list(zlib_results),
        "scihub_mirrors": list(scihub_results),
    }


def _dedupe_preserve_order(items: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _extract_slum_active_origins(
    site_obj: Dict[str, Any],
    *,
    skip_download_section: bool = True,
    host_must_contain: Optional[str] = None,
    host_must_not_prefix: Optional[str] = None,
) -> List[str]:
    """
    Open SLUM site kaydından UP ve PROTECTED durumundaki erişilebilir alan adlarını
    öncelik sırasına göre (UP -> PROTECTED, core -> supplementary, düşük gecikme) ayıklar.
    """
    domains = site_obj.get("domains") or []
    ranked: List[tuple[int, int, float, str]] = []

    for dom in domains:
        if not isinstance(dom, dict):
            continue
        status = str(dom.get("status") or "").upper()
        if status not in ("UP", "PROTECTED"):
            continue

        if skip_download_section and str(dom.get("section") or "").lower() == "download":
            continue

        raw_url = str(dom.get("url") or "").strip().rstrip("/")
        parsed = urlparse(raw_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            continue

        host_l = parsed.netloc.lower()
        if host_must_contain and host_must_contain not in host_l:
            continue
        if host_must_not_prefix and host_l.startswith(host_must_not_prefix):
            continue

        origin = f"{parsed.scheme}://{parsed.netloc}"
        status_rank = 0 if status == "UP" else 1
        role_rank = 0 if str(dom.get("role") or "").lower() == "core" else 1
        last_check = dom.get("last_check") or {}
        lat = last_check.get("latency_ms")
        latency = float(lat) if isinstance(lat, (int, float)) else 99999.0
        ranked.append((status_rank, role_rank, latency, origin))

    ranked.sort(key=lambda t: (t[0], t[1], t[2]))
    return _dedupe_preserve_order([item[3] for item in ranked])


def parse_slum_mirrors(payload: Dict[str, Any]) -> Dict[str, List[str]]:
    """Open SLUM status.json çıktısından book_mirrors, zlib_mirrors ve scihub_mirrors şablonlarını üretir."""
    sites_by_id: Dict[str, Dict[str, Any]] = {}
    for site in payload.get("sites") or []:
        if isinstance(site, dict) and site.get("id"):
            sites_by_id[str(site["id"]).lower()] = site

    libgen_origins = _extract_slum_active_origins(sites_by_id.get("libgen", {}))
    annas_origins = _extract_slum_active_origins(
        sites_by_id.get("annas", {}),
        skip_download_section=True,
        host_must_not_prefix="software.",
    )
    zlib_origins = _extract_slum_active_origins(sites_by_id.get("zlibrary", {}))
    scihub_origins = _extract_slum_active_origins(
        sites_by_id.get("scihub", {}),
        host_must_contain="sci-hub",
    )

    book_mirrors = _dedupe_preserve_order(
        [f"{o}/ads.php?md5={{md5}}" for o in libgen_origins]
        + [f"{o}/md5/{{md5}}" for o in annas_origins]
    )
    zlib_mirrors = _dedupe_preserve_order(
        [f"{o}/md5/{{md5}}" for o in annas_origins]
        + [f"{o}/s/{{md5}}" for o in zlib_origins]
    )
    scihub_mirrors = _dedupe_preserve_order(
        [f"{o}/{{doi}}" for o in scihub_origins]
        + [f"{o}/scidb/{{doi}}" for o in annas_origins]
    )

    return {
        "book_mirrors": book_mirrors,
        "zlib_mirrors": zlib_mirrors,
        "scihub_mirrors": scihub_mirrors,
    }


async def sync_mirrors_from_slum(force: bool = False, timeout: float = 10.0) -> Dict[str, Any]:
    """
    https://open-slum.org/status.json kaynağından aktif (UP + PROTECTED) aynaları çekip
    config.json dosyasını güvenli biçimde günceller. Boş dönen kategoride mevcut aynaları korur.
    """
    now_mono = time.monotonic()
    current_cfg = load_config()

    if not force and _slum_sync_state["last_synced_at"] and (
        now_mono - float(_slum_sync_state["last_attempt_mono"] or 0.0) < SLUM_SYNC_COOLDOWN
    ):
        return {
            "status": "ok",
            "synced": False,
            "skipped_recent": True,
            "slum_generated_at": _slum_sync_state["slum_generated_at"],
            "last_synced_at": _slum_sync_state["last_synced_at"],
            "counts": _slum_sync_state["counts"],
            "config": current_cfg,
        }

    _slum_sync_state["last_attempt_mono"] = now_mono
    headers = {
        "User-Agent": "LocalMetaSearch/2.2 (http://localhost:8000)",
        "Accept": "application/json",
    }

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
        resp = await client.get(SLUM_STATUS_URL)
        resp.raise_for_status()
        payload = resp.json()

    if not isinstance(payload, dict) or not isinstance(payload.get("sites"), list):
        raise ValueError("Open SLUM yanıtı beklenen JSON biçiminde değil.")

    parsed = parse_slum_mirrors(payload)

    # Boş gelen kategorilerde mevcut çalışan config.json yedeklerini koru
    merged_cfg = {
        "book_mirrors": parsed["book_mirrors"] or current_cfg.get("book_mirrors", []),
        "zlib_mirrors": parsed["zlib_mirrors"] or current_cfg.get("zlib_mirrors", []),
        "scihub_mirrors": parsed["scihub_mirrors"] or current_cfg.get("scihub_mirrors", []),
    }

    save_config(merged_cfg)

    # Ayna sağlık önbelleğini sıfırla ki yeni adresler hemen kullanılsın
    _mirror_health_cache["checked_at"] = 0.0
    _mirror_health_cache["book_mirrors"] = []
    _mirror_health_cache["zlib_mirrors"] = []
    _mirror_health_cache["scihub_mirrors"] = []

    now_iso = datetime.now(timezone.utc).isoformat()
    counts = {
        "book_mirrors": len(parsed["book_mirrors"]),
        "zlib_mirrors": len(parsed["zlib_mirrors"]),
        "scihub_mirrors": len(parsed["scihub_mirrors"]),
    }
    _slum_sync_state["last_synced_at"] = now_iso
    _slum_sync_state["slum_generated_at"] = payload.get("generated_at")
    _slum_sync_state["counts"] = counts
    _slum_sync_state["last_error"] = None

    return {
        "status": "ok",
        "synced": True,
        "skipped_recent": False,
        "slum_generated_at": payload.get("generated_at"),
        "last_synced_at": now_iso,
        "counts": counts,
        "config": merged_cfg,
    }


@app.post("/api/mirrors/sync-slum")
async def api_sync_slum(force: bool = Query(default=True)) -> Dict[str, Any]:
    """Open SLUM (open-slum.org/status.json) üzerinden aktif aynaları senkronize eder."""
    try:
        return await sync_mirrors_from_slum(force=force)
    except Exception as exc:
        _slum_sync_state["last_error"] = str(exc)
        if not force:
            return {
                "status": "error",
                "synced": False,
                "skipped_recent": False,
                "error": f"Open SLUM erişilemedi (mevcut config.json korundu): {exc}",
                "last_synced_at": _slum_sync_state["last_synced_at"],
                "config": load_config(),
            }
        raise HTTPException(
            status_code=502,
            detail=f"Open SLUM (open-slum.org/status.json) üzerinden aynalar çekilemedi: {exc}",
        ) from exc


@app.get("/api/mirrors/check")
async def check_mirrors() -> Dict[str, Any]:
    """config.json içindeki ayna alan adlarını 5 sn zaman aşımıyla paralel olarak test eder."""
    return await _refresh_mirror_health_cache()


def _build_md5_mirror_url(template: str, md5_lower: str) -> Optional[str]:
    if "{md5}" not in template:
        return None
    url = template.replace("{md5}", md5_lower)
    if not url.startswith(("http://", "https://")):
        return None
    return url


@app.get("/api/download/{md5}")
async def smart_download_redirect(
    md5: str,
    source: str = Query(default="libgen", max_length=32),
) -> RedirectResponse:
    """
    Akıllı Ayna Yönlendirmesi (Smart Redirect):
    - `source=zlibrary` için `zlib_mirrors`, diğer kitaplar için `book_mirrors` listesini kullanır.
    - 10 dakikalık TTL önbelleğindeki en hızlı aktif aynayı seçer.
    - Seçilen ayna yanıt vermezse (timeout / 404 / 5xx / bağlantı hatası) önbellekte
      devre dışı işaretleyip sıradaki çalışan aynaya otomatik geçer.
    - Tüm aynalar arka plandan erişilemezse (ör. ISS/ağ kısıtı) tarayıcı üzerinden
      erişim şansı için ilk yapılandırılmış aynaya doğrudan 302 yönlendirmesi yapar.
    """
    md5_clean = md5.strip().lower()
    if not MD5_RE.match(md5_clean):
        raise HTTPException(status_code=400, detail="Geçersiz MD5 kodu (32 karakter hex olmalıdır).")

    mirror_key = "zlib_mirrors" if source.strip().lower() == "zlibrary" else "book_mirrors"
    cfg = load_config()
    configured = [tpl for tpl in cfg.get(mirror_key, []) if "{md5}" in tpl]
    if not configured and mirror_key == "zlib_mirrors":
        mirror_key = "book_mirrors"
        configured = [tpl for tpl in cfg.get("book_mirrors", []) if "{md5}" in tpl]
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="config.json içinde geçerli bir indirme aynası tanımlı değil.",
        )

    now = time.monotonic()
    cache_age = now - float(_mirror_health_cache.get("checked_at") or 0.0)
    cached_list: List[Dict[str, Any]] = _mirror_health_cache.get(mirror_key) or []

    # Önbellek boşsa veya 10 dakikalık TTL dolmuşsa paralel kontrol yap
    if not cached_list or cache_age > MIRROR_CACHE_TTL:
        refreshed = await _refresh_mirror_health_cache(cfg)
        cached_list = refreshed[mirror_key]

    # Çalışıyor olarak işaretlenenleri gecikme süresine göre en hızlıdan sırala
    healthy_entries = sorted(
        [e for e in cached_list if e.get("ok") and e.get("template") in configured],
        key=lambda e: float(e.get("latency_ms") or 99999.0),
    )

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LocalMetaSearch/1.0",
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    }

    if healthy_entries:
        async with httpx.AsyncClient(timeout=3.5, follow_redirects=True, headers=headers) as client:
            for entry in healthy_entries:
                tpl = entry["template"]
                target_url = _build_md5_mirror_url(tpl, md5_clean)
                if not target_url:
                    continue
                try:
                    resp = await client.head(target_url)
                    if resp.status_code in (403, 405, 501):
                        resp = await client.get(target_url)
                    if 200 <= resp.status_code < 400:
                        return RedirectResponse(
                            url=target_url,
                            status_code=302,
                            headers={
                                "X-Selected-Mirror": str(entry.get("host") or ""),
                                "Cache-Control": "no-store",
                            },
                        )
                    # 404 / 5xx durumunda bu aynayı önbellekte geçici olarak devre dışı işaretle
                    entry["ok"] = False
                    entry["message"] = f"Erişilemiyor (HTTP {resp.status_code})"
                except httpx.RequestError:
                    entry["ok"] = False
                    entry["message"] = "Erişilemiyor (Bağlantı/Zaman aşımı)"

    # Hiçbir ayna backend'den yanıt vermediyse ilk aynaya yedek yönlendirme yap
    fallback_url = _build_md5_mirror_url(configured[0], md5_clean)
    if not fallback_url:
        raise HTTPException(status_code=502, detail="Geçerli bir ayna adresi oluşturulamadı.")

    fallback_host = urlparse(fallback_url).netloc
    return RedirectResponse(
        url=fallback_url,
        status_code=302,
        headers={
            "X-Selected-Mirror": fallback_host,
            "X-Mirror-Fallback": "true",
            "Cache-Control": "no-store",
        },
    )


def _build_doi_mirror_url(template: str, doi_clean: str) -> Optional[str]:
    if "{doi}" not in template:
        return None
    url = template.replace("{doi}", quote(doi_clean, safe="/:._-()"))
    if not url.startswith(("http://", "https://")):
        return None
    return url


@app.get("/api/paper/download")
async def smart_paper_download_redirect(
    doi: str = Query(..., min_length=3, max_length=256),
) -> RedirectResponse:
    """
    Makale (DOI) için Akıllı Ayna Yönlendirmesi:
    - 10 dakikalık TTL önbelleğindeki en hızlı aktif DOI aynasını seçer.
    - Seçilen ayna yanıt vermezse sıradaki çalışan aynaya geçer.
    - Arka planda ISS engeli nedeniyle tüm aynalar kapalı görünse bile hata döndürmek yerine
      listenin ilk sırasındaki aynaya (`scihub_mirrors[0]`) doğrudan 302 yönlendirmesi yapar.
    """
    doi_clean = normalize_doi(doi)
    if not doi_clean:
        raise HTTPException(status_code=400, detail="Geçerli bir DOI numarası sağlanmalıdır.")

    cfg = load_config()
    configured = [tpl for tpl in cfg.get("scihub_mirrors", []) if "{doi}" in tpl]
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="config.json içinde geçerli bir makale/Sci-Hub aynası tanımlı değil.",
        )

    now = time.monotonic()
    cache_age = now - float(_mirror_health_cache.get("checked_at") or 0.0)
    cached_list: List[Dict[str, Any]] = _mirror_health_cache.get("scihub_mirrors") or []

    if not cached_list or cache_age > MIRROR_CACHE_TTL:
        refreshed = await _refresh_mirror_health_cache(cfg)
        cached_list = refreshed["scihub_mirrors"]

    healthy_entries = sorted(
        [e for e in cached_list if e.get("ok") and e.get("template") in configured],
        key=lambda e: float(e.get("latency_ms") or 99999.0),
    )

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LocalMetaSearch/1.0",
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    }

    if healthy_entries:
        async with httpx.AsyncClient(timeout=3.5, follow_redirects=True, headers=headers) as client:
            for entry in healthy_entries:
                tpl = entry["template"]
                target_url = _build_doi_mirror_url(tpl, doi_clean)
                if not target_url:
                    continue
                try:
                    resp = await client.head(target_url)
                    if resp.status_code in (403, 405, 501):
                        resp = await client.get(target_url)
                    if 200 <= resp.status_code < 400:
                        return RedirectResponse(
                            url=target_url,
                            status_code=302,
                            headers={
                                "X-Selected-Mirror": str(entry.get("host") or ""),
                                "Cache-Control": "no-store",
                            },
                        )
                    entry["ok"] = False
                    entry["message"] = f"Erişilemiyor (HTTP {resp.status_code})"
                except httpx.RequestError:
                    entry["ok"] = False
                    entry["message"] = "Erişilemiyor (Bağlantı/Zaman aşımı)"

    # Tüm aynalar arka plandan kapalı görünse bile scihub_mirrors[0] adresine doğrudan 302 yönlendir
    fallback_url = _build_doi_mirror_url(configured[0], doi_clean)
    if not fallback_url:
        raise HTTPException(status_code=502, detail="Geçerli bir makale ayna adresi oluşturulamadı.")

    fallback_host = urlparse(fallback_url).netloc
    return RedirectResponse(
        url=fallback_url,
        status_code=302,
        headers={
            "X-Selected-Mirror": fallback_host,
            "X-Mirror-Fallback": "true",
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/config")
def api_update_config(payload: MirrorConfig) -> Dict[str, Any]:
    """config.json içindeki ayna ayarlarını doğrular ve kaydeder."""
    validated = {
        "book_mirrors": validate_mirror_list(payload.book_mirrors, "Kitap Aynaları"),
        "zlib_mirrors": validate_mirror_list(payload.zlib_mirrors, "Z-Library Aynaları"),
        "scihub_mirrors": validate_mirror_list(payload.scihub_mirrors, "Sci-Hub Aynaları"),
    }
    try:
        save_config(validated)
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"config.json kaydedilemedi: {exc}",
        ) from exc
    # Ayarlar değişince ayna sağlık önbelleğini sıfırla
    _mirror_health_cache["checked_at"] = 0.0
    _mirror_health_cache["book_mirrors"] = []
    _mirror_health_cache["zlib_mirrors"] = []
    _mirror_health_cache["scihub_mirrors"] = []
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


def _query_local_books(
    q_clean: str,
    ext_clean: str,
    lang_clean: str,
    source_clean: str,
    year_min: Optional[int],
    year_max: Optional[int],
    sort_clean: str,
    page: int,
) -> Dict[str, Any]:
    """Yerel SQLite + FTS5 veritabanında senkron (thread-safe) kitap sorgusu çalıştırır."""
    conn = get_readonly_db()
    try:
        has_source = db_has_source_column(conn)
        source_select = "b.source" if has_source else "'libgen_nonfiction' AS source"
        offset = (page - 1) * PER_PAGE

        where_clauses: List[str] = []
        params: List[Any] = []

        if source_clean in ("libgen_nonfiction", "libgen_fiction", "zlibrary"):
            if has_source:
                where_clauses.append("b.source = ?")
                params.append(source_clean)
            elif source_clean != "libgen_nonfiction":
                return {"items": [], "total": 0}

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

        if q_clean and MD5_RE.match(q_clean):
            where_clauses.append("b.md5 = ?")
            params.append(q_clean.lower())
            where_sql = "WHERE " + " AND ".join(where_clauses)
            order_sql = build_order_by(sort_clean, use_fts=False)

            count_sql = f"SELECT COUNT(*) AS cnt FROM books b {where_sql}"
            total = int(conn.execute(count_sql, params).fetchone()["cnt"])

            data_sql = (
                "SELECT b.id, b.title, b.author, b.year, b.language, "
                f"b.extension, b.filesize, b.md5, {source_select} "
                f"FROM books b {where_sql} "
                f"ORDER BY {order_sql} LIMIT ? OFFSET ?"
            )
            rows = conn.execute(data_sql, [*params, PER_PAGE, offset]).fetchall()

        elif q_clean:
            fts_query = build_fts_query(q_clean)
            if not fts_query:
                return {"items": [], "total": 0}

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
                f"b.extension, b.filesize, b.md5, {source_select} "
                "FROM books_fts "
                "JOIN books b ON b.id = books_fts.rowid "
                f"{where_sql} "
                f"ORDER BY {order_sql} "
                "LIMIT ? OFFSET ?"
            )
            rows = conn.execute(data_sql, [*fts_params, PER_PAGE, offset]).fetchall()

        else:
            where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            order_sql = build_order_by(sort_clean, use_fts=False)

            cached_stats = _stats_cache.get("data")
            if not where_clauses and cached_stats and cached_stats.get("db_exists"):
                total = int(cached_stats["total_books"])
            elif (
                len(where_clauses) == 1
                and where_clauses[0] == "b.source = ?"
                and cached_stats
                and source_clean in (cached_stats.get("sources") or {})
            ):
                total = int(cached_stats["sources"][source_clean])
            else:
                count_sql = f"SELECT COUNT(*) AS cnt FROM books b {where_sql}"
                total = int(conn.execute(count_sql, params).fetchone()["cnt"])

            data_sql = (
                "SELECT b.id, b.title, b.author, b.year, b.language, "
                f"b.extension, b.filesize, b.md5, {source_select} "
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
                "source": row["source"] or "libgen_nonfiction",
                "direct_url": None,
                "extra_links": [],
            }
            for row in rows
        ]
        return {"items": items, "total": total}
    finally:
        conn.close()


@app.get("/api/books/search")
async def search_books(
    q: str = Query(default="", max_length=300),
    ext: str = Query(default="", max_length=32),
    lang: str = Query(default="", max_length=64),
    source: str = Query(default="all", max_length=32),
    year_from: Optional[str] = Query(default=None, max_length=10),
    year_to: Optional[str] = Query(default=None, max_length=10),
    sort: str = Query(default="relevance", max_length=32),
    page: int = Query(default=1, ge=1, le=10000),
) -> Dict[str, Any]:
    """
    Çoklu kaynaklı kitap araması:
    - Yerel SQLite FTS5 (`libgen_nonfiction`, `libgen_fiction`)
    - Canlı açık kaynak API'ler (`gutenberg`, `archive` — 4 sn timeout, hata sessizce atlanır)
    """
    t0 = time.perf_counter()
    year_min = parse_optional_year(year_from, "year_from")
    year_max = parse_optional_year(year_to, "year_to")
    sort_clean = sort.strip().lower()
    if sort_clean not in ALLOWED_SORTS:
        sort_clean = "relevance"

    source_clean = source.strip().lower()
    if source_clean not in ALLOWED_SOURCES:
        source_clean = "all"

    q_clean = q.strip()
    ext_clean = ext.strip().lower()
    lang_clean = lang.strip()

    # Yalnızca canlı Gutenberg seçildiyse
    if source_clean == "gutenberg":
        if not q_clean:
            return {
                "items": [],
                "total": 0,
                "page": page,
                "per_page": PER_PAGE,
                "total_pages": 0,
                "query": "",
                "sort": sort_clean,
                "source": source_clean,
                "live_counts": {"gutenberg": 0, "archive": 0},
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        g_res = await fetch_gutendex_books(q_clean, ext=ext_clean, lang=lang_clean, limit=PER_PAGE, page=page)
        total = g_res["total"]
        return {
            "items": g_res["items"],
            "total": total,
            "page": page,
            "per_page": PER_PAGE,
            "total_pages": math.ceil(total / 32) if total > 0 else 0,
            "query": q_clean,
            "sort": sort_clean,
            "source": source_clean,
            "live_counts": {"gutenberg": len(g_res["items"]), "archive": 0},
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # Yalnızca canlı Internet Archive seçildiyse
    if source_clean == "archive":
        if not q_clean:
            return {
                "items": [],
                "total": 0,
                "page": page,
                "per_page": PER_PAGE,
                "total_pages": 0,
                "query": "",
                "sort": sort_clean,
                "source": source_clean,
                "live_counts": {"gutenberg": 0, "archive": 0},
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        a_res = await fetch_internet_archive_books(
            q_clean, lang=lang_clean, year_from=year_min, year_to=year_max, limit=10, page=page
        )
        total = a_res["total"]
        return {
            "items": a_res["items"],
            "total": total,
            "page": page,
            "per_page": 10,
            "total_pages": min(100, math.ceil(total / 10)) if total > 0 else 0,
            "query": q_clean,
            "sort": sort_clean,
            "source": source_clean,
            "live_counts": {"gutenberg": 0, "archive": len(a_res["items"])},
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # Yerel sorgu (+ source == "all" & q dolu & 1. sayfada canlı Gutenberg ve Internet Archive paralel)
    include_live = source_clean == "all" and bool(q_clean) and not MD5_RE.match(q_clean) and page == 1

    try:
        local_task = asyncio.to_thread(
            _query_local_books,
            q_clean,
            ext_clean,
            lang_clean,
            source_clean,
            year_min,
            year_max,
            sort_clean,
            page,
        )

        if include_live:
            gutenberg_task = fetch_gutendex_books(q_clean, ext=ext_clean, lang=lang_clean, limit=4, page=1)
            archive_task = fetch_internet_archive_books(
                q_clean, lang=lang_clean, year_from=year_min, year_to=year_max, limit=4, page=1
            )
            local_res, g_res, a_res = await asyncio.gather(
                local_task, gutenberg_task, archive_task, return_exceptions=True
            )
            if isinstance(local_res, Exception):
                raise local_res
            g_items = g_res["items"] if isinstance(g_res, dict) else []
            a_items = a_res["items"] if isinstance(a_res, dict) else []
        else:
            local_res = await local_task
            g_items = []
            a_items = []

        local_items = local_res["items"]
        local_total = local_res["total"]
        live_items = g_items + a_items

        if live_items:
            if sort_clean == "relevance" and len(local_items) > 4:
                # İlk 4 yerel sonucun hemen ardından canlı açık erişim sonuçlarını göster
                merged_items = local_items[:4] + live_items + local_items[4:]
            else:
                merged_items = local_items + live_items
        else:
            merged_items = local_items

        total = local_total + len(live_items)
        total_pages = math.ceil(local_total / PER_PAGE) if local_total > 0 else (1 if live_items else 0)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        return {
            "items": merged_items,
            "total": total,
            "page": page,
            "per_page": PER_PAGE,
            "total_pages": total_pages,
            "query": q_clean,
            "sort": sort_clean,
            "source": source_clean,
            "live_counts": {"gutenberg": len(g_items), "archive": len(a_items)},
            "elapsed_ms": elapsed_ms,
        }
    except HTTPException:
        raise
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


@app.websocket("/ws/lifecycle")
async def websocket_lifecycle(websocket: WebSocket) -> None:
    """
    Açık tarayıcı sekmelerini takip eder.
    Masaüstü başlatıcıyla (LMS_AUTO_SHUTDOWN=1) çalıştırıldığında son sekme
    kapatıldıktan 4 saniye sonra (F5 yenileme toleransı) sunucuyu tamamen kapatır.
    """
    await websocket.accept()
    _lifecycle_state["clients"] += 1
    _lifecycle_state["ever_connected"] = True
    prev = _lifecycle_state.get("shutdown_task")
    if prev is not None and not prev.done():
        prev.cancel()
        _lifecycle_state["shutdown_task"] = None

    try:
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text("pong")
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        _lifecycle_state["clients"] = max(0, int(_lifecycle_state["clients"]) - 1)
        if _auto_shutdown_enabled() and _lifecycle_state["clients"] <= 0:
            _schedule_shutdown(AUTO_SHUTDOWN_GRACE_SEC)


@app.get("/")
def serve_index() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Arayüz dosyası (static/index.html) bulunamadı.")
    return FileResponse(str(index_file))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=False)
