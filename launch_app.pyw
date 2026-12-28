#!/usr/bin/env python3
"""
Masaüstü Başlatıcı (Yerel Meta-Arama)

Çift tıklandığında siyah terminal penceresi açmadan FastAPI sunucusunu
`http://127.0.0.1:8000` üzerinde başlatır ve varsayılan tarayıcıda açar.
Tarayıcı sekmesi/penceresi çarpı (X) ile kapatıldığında 4 saniye içinde
tüm yerel sunucuyu arka plan dahil tamamen sonlandırır.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8000
APP_URL = f"http://{HOST}:{PORT}"


def _ensure_stdio() -> None:
    """pythonw.exe altında sys.stdout/sys.stderr None olabileceği için devnull'a bağlar."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _is_port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def _open_browser_when_ready() -> None:
    """Sunucu portu dinlemeye başladığı anda tarayıcıyı açar."""
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if _is_port_open(HOST, PORT, timeout=0.3):
            webbrowser.open(APP_URL)
            return
        time.sleep(0.2)


def main() -> None:
    _ensure_stdio()
    os.chdir(str(BASE_DIR))
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))

    no_browser = "--no-browser" in sys.argv

    # Sunucu zaten çalışıyorsa yeni kopya açma; sadece tarayıcıyı açıp çık
    if _is_port_open(HOST, PORT):
        if not no_browser:
            webbrowser.open(APP_URL)
        return

    # Tarayıcı kapandığında otomatik kapanma modunu etkinleştir
    os.environ["LMS_AUTO_SHUTDOWN"] = "1"

    if not no_browser:
        threading.Thread(target=_open_browser_when_ready, daemon=True).start()

    import uvicorn
    import app as lms_app

    config = uvicorn.Config(
        app=lms_app.app,
        host=HOST,
        port=PORT,
        log_level="warning",
        log_config=None,  # pythonw.exe altında isatty() hatasını önler
    )
    server = uvicorn.Server(config)
    lms_app.app.state.uvicorn_server = server
    server.run()


if __name__ == "__main__":
    main()
