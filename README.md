# Yerel Mini Kitap ve Makale Arama Motoru (Local Meta-Search App)

Bilgisayarınızda minimum disk alanı kullanarak (kitap dosyalarının kendisini indirmeden, yalnızca **metadata** üzerinden) milyonlarca kayıt arasında milisaniyeler içinde çoklu kaynaklı kitap araması ve **OpenAlex API** üzerinden canlı akademik makale araması yapabilen, tamamen yerel (`localhost`) ve açık kaynaklı web uygulaması.

> **Ücretsiz ve Açık Kullanım:** Bu proje **MIT Lisansı** ile tamamen **ücretsiz** ve herkese açık olarak sunulmaktadır. Projeyi kendi bilgisayarınızda çalıştırabilir, kopyalayabilir ve dilediğiniz gibi geliştirebilirsiniz.

---

## Yapay Zekâ (AI) Şeffaflık Beyanı ve Sorumluluk Reddi

* **Yapay Zekâ ile Hazırlanmıştır:** Bu web uygulamasının backend/frontend yazılım kodu, arayüz tasarımı ve dokümantasyonu **yapay zekâ (AI)** desteğiyle hazırlanmıştır.
* **Yalnızca Metadata İndeksleme:** Bu uygulama herhangi bir kitap, PDF veya telifli eser dosyası **barındırmaz, depolamaz veya dağıtmaz**. Yerel SQLite veritabanı yalnızca bibliyografik üst verileri (başlık, yazar, yıl, dil, format, boyut, MD5, kaynak) indeksler; canlı sekmeler ise açık bibliyografik API'ler (**OpenAlex**, **Gutendex / Project Gutenberg**, **Internet Archive**) üzerinden arama yapar.
* **Sorumluluk Reddi:** `config.json` ve **Ayarlar** ekranı üzerinden yapılandırılan tüm harici ayna (mirror) adreslerinin seçimi, kullanımı ve ilgili ülkedeki telif hakları ile yerel mevzuata uygunluk sorumluluğu **tamamen kullanıcıya aittir**. Yazılımın kullanımı, harici bağlantılar veya veri doğruluğu konusunda hiçbir hukuki ya da teknik sorumluluk kabul edilmemektedir.
* **Hata ve Öneri Bildirimi:** Karşılaştığınız hata, eksik veya geliştirme önerilerini [GitHub Issues](https://github.com/TeslaReisinFedaisi/local-meta-search/issues) üzerinden paylaşabilirsiniz.

---

## Özellikler

- **Çoklu Kaynak (Multi-Source) Arama:**
  - **Yerel SQLite + FTS5:** `LibGen` (Non-Fiction), `LibGen Fiction` (Roman/Edebiyat) ve `Z-Library` (Türkçe & İngilizce) koleksiyonlarını tek bir `books.db` içinde `source` etiketiyle birlikte indeksler (51M+ kitapta milisaniyeler içinde arama).
  - **Canlı Açık Erişim API'leri (Sıfır Disk Alanı):** **Gutendex (Project Gutenberg)** ve **Internet Archive** üzerinden 4 sn zaman aşımı korumasıyla paralel canlı arama.
  - **Canlı Akademik Makale Araması (OpenAlex):** Temizlenmiş saf DOI (`10.xxxx/...`), öncelikli yeşil **Açık Erişim PDF (Doğrudan İndir)** butonu, **Google Scholar'da PDF Ara**, akıllı **Sci-Hub / Anna's Archive SciDB** yönlendirmesi (`/api/paper/download`) ve 2021+ makaleler için SciDB yönlendirme ipucu.
- **Yüksek Hızlı Streaming Aktarıcılar (`import_libgen.py`, `import_fiction.py`, `import_zlib.py`):** GB boyutundaki MySQL dökümlerini ve sıkıştırılmış `.jsonl.seekable.zst` arşivlerini diske açmadan / RAM'e yüklemeden satır satır aktarır; MD5 tekilleştirmesi yapar.
- **Open SLUM (`open-slum.org`) Otomatik & Manuel Ayna Senkronizasyonu (`POST /api/mirrors/sync-slum`):**
  - Sunucu açılışında ve site her açıldığında (5 dk soğuma korumasıyla) `https://open-slum.org/status.json` üzerinden dünya genelinde aktif (`UP` ve `PROTECTED`) **LibGen**, **Anna's Archive**, **Z-Library** ve **Sci-Hub** alan adlarını otomatik çekip URL şablonlarına dönüştürerek `config.json` dosyasını günceller.
  - **Ayarlar** penceresindeki **"SLUM'dan Güncelle"** butonuyla istenen her an tek tıkla manuel senkronizasyon yapılabilir; erişim hatasında veya boş dönen kategoride mevcut `config.json` yedekleri korunur.
- **Akıllı Ayna Yönetimi & Otomatik Yedekleme (`/api/download/{md5}`, `/api/paper/download` & `/api/mirrors/check`):**
  - 10 dakikalık TTL önbellekli akıllı yönlendirme, çalışan en hızlı aynayı seçer; 404/5xx/zaman aşımı durumunda sıradaki aynaya geçer; arka plan ISS engeli varsa tarayıcıdaki VPN/bağlantı üzerinden açılması için ilk aynaya (`book_mirrors[0]` / `zlib_mirrors[0]` / `scihub_mirrors[0]`) doğrudan `302` yönlendirmesi yapar.
  - **Ayarlar → Aynaları Test Et** gerçek bir MD5 ile tam indirme yolunu test ederek sahte/404 dönen siteleri anında ayıklar.
- **Masaüstü Başlatıcı ve Otomatik Kapanma (`launch_app.pyw` & `/ws/lifecycle`):** Windows'ta siyah terminal penceresi açmadan çift tıkla başlatma; `F5` yenilemelerini kesintiye uğratmadan (4 sn tolerans) son tarayıcı sekmesi **X** ile kapatıldığında arka plandaki tüm yerel sunucu süreçlerini otomatik sonlandırma.
- **Gelişmiş Filtreleme, Sıralama ve Modern Koyu Arayüz:** Kaynak, Format (`PDF`, `EPUB`, `DJVU`, `MOBI`, `AZW3`), esnek Dil (`Turkish`, `English`, `German`, `French`, `Russian` vb.), Yayın Yılı aralığı (`Min–Max`), 5 sıralama seçeneği, **Kart / Kompakt Liste** görünüm geçişi ve numaralı sayfalama.

---

## Proje Yapısı

```text
local-meta-search/
├── app.py               # FastAPI backend (FTS5, OpenAlex, Gutendex, Archive.org, Smart Redirect)
├── import_libgen.py     # Streaming Non-Fiction SQL -> SQLite + FTS5 aktarıcı (--sample & koruma modu)
├── import_fiction.py    # Streaming LibGen Fiction SQL -> mevcut books.db aktarıcı
├── import_zlib.py       # Streaming Z-Library (.jsonl.seekable.zst) -> books.db (yalnızca TR & EN)
├── backup_db.py         # Kompakt zstd veritabanı yedekleme ve tek komutla geri yükleme aracı
├── launch_app.pyw       # Penceresiz masaüstü başlatıcı (sekme kapanınca otomatik sunucu durdurma)
├── config.json          # Özelleştirilebilir kitap, Z-Library ve Sci-Hub/SciDB ayna şablonları
├── requirements.txt     # Python bağımlılıkları (fastapi, uvicorn, httpx, zstandard)
├── LICENSE              # MIT Lisansı
├── README.md            # Kurulum, metadata kaynak rehberi ve sorumluluk beyanı
├── data/                # İndirilen .sql dump dosyalarının geçici konumu (git'e eklenmez)
└── static/
    ├── index.html       # Tek sayfalık web arayüzü
    ├── style.css        # Modern koyu/aydınlık tema & responsive özel CSS
    ├── app.js           # Arayüz mantığı ve WebSocket yaşam döngüsü (Vanilla JavaScript)
    └── app_icon.ico     # Windows masaüstü kısayolu için uygulama simgesi
```

---

## Kurulum ve Çalıştırma (Adım Adım)

### Gereksinimler
- **Python 3.10+** (SQLite FTS5 desteği standart Python kurulumunda yer alır)

### 1. Depoyu Klonlayın ve Bağımlılıkları Kurun

**Windows (PowerShell):**
```powershell
git clone https://github.com/TeslaReisinFedaisi/local-meta-search.git
cd local-meta-search
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**macOS / Linux:**
```bash
git clone https://github.com/TeslaReisinFedaisi/local-meta-search.git
cd local-meta-search
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

---

## Veritabanı (Metadata) Dosyaları Nereden İndirilir ve Nasıl Kullanılır?

Bu depoda büyük veritabanı dosyaları (`books.db`, `.sql`) yer almaz. Kendi yerel arama indeksinizi oluşturmak için 3 seçeneğiniz vardır:

### Seçenek A: Hızlı Test Modu (`--sample`)
Hiçbir büyük dosya indirmeden 30 örnek kitapla (Türkçe & İngilizce) hemen denemek için:
```bash
python import_libgen.py --sample
```
*(Ayrıca hiç veritabanı oluşturmasanız bile **Gutenberg (Canlı)**, **Internet Archive (Canlı)** ve **Akademik Makaleler (OpenAlex)** kaynakları doğrudan çalışır.)*

### Seçenek B: Hazır SQL Metadata Dökümleri (Internet Archive — En Kolay Yol)
`import_libgen.py` ve `import_fiction.py` scriptleri doğrudan LibGen MySQL metadata dökümleriyle çalışır. Güncel metadata anlık görüntülerini **Internet Archive** üzerinden indirebilirsiniz (ör. [libgen-20250603](https://archive.org/details/libgen-20250603)):

1. **LibGen Non-Fiction (4,5M+ kitap):**
   - `libgen_compact_2025-06-03.rar` (~506 MB) arşivini indirip içindeki `libgen_compact.sql` dosyasını `data/` klasörüne çıkarın (`data/libgen_compact.sql`).
   - Aktarımı başlatın:
     ```bash
     python import_libgen.py --table updated
     ```
2. **LibGen Fiction / Roman-Edebiyat (2,6M+ kitap — opsiyonel):**
   - `fiction_2025-06-03.rar` (veya `fiction_2023-05-13.rar`) arşivini indirip içindeki `fiction.sql` dosyasını `data/` klasörüne çıkarın (`data/fiction.sql`).
   - Mevcut Non-Fiction kayıtlarını silmeden Fiction verilerini ekleyin:
     ```bash
     python import_fiction.py
     ```
3. **Disk Temizliği:** Aktarım tamamlanıp doğrulandıktan sonra `data/` içindeki geçici `.rar` ve `.sql` dosyalarını silebilirsiniz; uygulama çalışırken yalnızca `books.db` dosyasını kullanır.

### Seçenek C: Genişletilmiş Metadata Torrent & Magnet Koleksiyonları
Daha kapsamlı ve güncel **yalnızca metadata (üst veri)** koleksiyonları (Z-Library `zlib3_records`, Internet Archive `ia2_records`, `upload_records`, Google Books, Goodreads, Nexus/STC akademik kayıtları vb.) için örnek magnet bağlantılarının derlendiği şu açık kaynaklı rehberi inceleyebilirsiniz:

- **Metadata Torrent / Magnet Listesi:** [hunterchen7/annas-archive-mcp — `torrents.md`](https://github.com/hunterchen7/annas-archive-mcp/blob/main/torrents.md)

**Nasıl Kullanılır?**
1. Yukarıdaki `torrents.md` sayfasındaki tablodan ilgilendiğiniz koleksiyonun `magnet:?xt=...` bağlantısını kopyalayın.
2. Açık kaynaklı bir BitTorrent istemcisi (ör. [qBittorrent](https://www.qbittorrent.org/) veya [Transmission](https://transmissionbt.com/)) ile magnet bağlantısını açarak yalnızca metadata arşivini bilgisayarınıza indirin.
3. İndirdiğiniz LibGen SQL dökümlerini `data/` klasörüne çıkarıp `python import_libgen.py` veya `python import_fiction.py` ile `books.db` veritabanına aktarın.
4. **Z-Library (`zlib3_records`, `.jsonl.seekable.zst`) Doğrudan Aktarım:** `torrents.md` listesindeki `zlib3_records` magnet dosyasını `aria2c` veya BitTorrent istemcisiyle `data/zlib/` klasörüne indirdikten sonra **diske açmadan** yalnızca Türkçe ve İngilizce kayıtları (MD5 tekilleştirmesiyle) eklemek için:
   ```bash
   python import_zlib.py --cleanup
   ```
   *(`--cleanup` parametresi aktarım doğrulandıktan sonra 21.4 GB'lık `.zst` dosyasını otomatik silerek disk alanını boşaltır.)*

> **Teşekkür:** Güncel metadata torrent ve magnet listesini derleyip açık kaynak topluluğuyla paylaştığı için **[@hunterchen7](https://github.com/hunterchen7)**'a ([annas-archive-mcp](https://github.com/hunterchen7/annas-archive-mcp)) ve açık ayna durum API'si (`status.json`) için **[Open SLUM](https://open-slum.org/)** projesine teşekkür ederiz!

---

## Uygulamayı Başlatma

```bash
uvicorn app:app --host 127.0.0.1 --port 8000
```
veya doğrudan:
```bash
python app.py
```

Tarayıcınızdan açın:
- **Web Arayüzü:** `http://127.0.0.1:8000` (veya `http://localhost:8000`)
- **API Dokümantasyonu (Swagger UI):** `http://127.0.0.1:8000/docs`

### Masaüstü Kısayoluyla Tek Tıkla Başlatma (Windows)

Terminal açmadan uygulamayı masaüstünden başlatmak ve son tarayıcı sekmesini kapattığınızda arka plandaki sunucunun otomatik kapanmasını sağlamak için `launch_app.pyw` kullanabilirsiniz:

```powershell
# Proje klasörü içindeyken masaüstünde kısayol oluşturur
$proj = (Get-Location).Path
$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut("$env:USERPROFILE\Desktop\Yerel Meta-Arama.lnk")
$sc.TargetPath = "$proj\.venv\Scripts\pythonw.exe"
$sc.Arguments = "`"$proj\launch_app.pyw`""
$sc.WorkingDirectory = $proj
$sc.IconLocation = "$proj\static\app_icon.ico,0"
$sc.Save()
```

- **F5 Koruması:** Sayfa yenilendiğinde 4 saniyelik tolerans süresi sayesinde sunucu kapanmaz.
- **Tam Temizlik:** Açık tüm uygulama sekmeleri kapatıldığında FastAPI sunucusu ve arka plandaki `pythonw.exe` süreci otomatik olarak sonlanır.

---

## Ayna (Mirror) Ayarları (`config.json`)

İndirme alan adları zamanla değişebildiği için adresler koda gömülmez. Proje kök dizinindeki `config.json` dosyasını veya arayüzün sağ üstündeki **Ayarlar** butonunu kullanarak düzenleyebilir, **Aynaları Test Et** ile tam indirme yollarını kontrol edebilirsiniz:

```json
{
  "book_mirrors": [
    "https://libgen.li/ads.php?md5={md5}",
    "https://libgen.gs/ads.php?md5={md5}",
    "https://libgen.la/ads.php?md5={md5}",
    "https://libgen.bz/ads.php?md5={md5}",
    "https://annas-archive.li/md5/{md5}",
    "https://annas-archive.org/md5/{md5}"
  ],
  "zlib_mirrors": [
    "https://annas-archive.org/md5/{md5}",
    "https://z-library.sk/s/{md5}",
    "https://singlelogin.re/s/{md5}"
  ],
  "scihub_mirrors": [
    "https://sci-hub.se/{doi}",
    "https://sci-hub.st/{doi}",
    "https://sci-hub.ru/{doi}",
    "https://annas-archive.li/scidb/{doi}",
    "https://annas-archive.org/scidb/{doi}"
  ]
}
```

---

## API Uç Noktaları (Endpoints)

| Metot | Yol | Açıklama |
| :--- | :--- | :--- |
| `GET` | `/api/books/search?q=...&source=...&ext=...&lang=...&year_from=...&year_to=...&sort=...&page=1` | Çoklu kaynaklı kitap araması (yerel FTS5 + canlı Gutenberg & Internet Archive) |
| `GET` | `/api/download/{md5}?source=...` | 10 dk TTL önbellekli akıllı kitap/Z-Library ayna yönlendirmesi (otomatik yedek geçişli `302`) |
| `GET` | `/api/paper/download?doi=...` | 10 dk TTL önbellekli akıllı Sci-Hub / Anna's Archive SciDB yönlendirmesi (otomatik `scihub_mirrors[0]` fallback) |
| `GET` | `/api/papers/search?q=...&page=1` | OpenAlex API üzerinden canlı akademik makale araması (temiz DOI + Açık Erişim PDF) |
| `GET` | `/api/config` | Mevcut `config.json` ayna ayarlarını döndürür |
| `POST` | `/api/config` | `config.json` ayna ayarlarını doğrular, kaydeder ve ayna önbelleğini sıfırlar |
| `POST` | `/api/mirrors/sync-slum?force=true` | `open-slum.org/status.json` üzerinden aktif (`UP`/`PROTECTED`) aynaları otomatik veya manuel senkronize eder |
| `GET` | `/api/mirrors/check` | Gerçek MD5/DOI yerleştirerek tüm ayna şablonlarının tam indirme yolunu test eder |
| `GET` | `/api/stats` | Toplam kitap sayısını, kaynak dağılımını, DB boyutunu ve dil/format listesini döndürür |
| `WS` | `/ws/lifecycle` | Masaüstü başlatıcı (`LMS_AUTO_SHUTDOWN=1`) modunda son sekme kapandığında sunucuyu otomatik durdurur |

---

## Veritabanı Yedekleme ve Geri Yükleme (`backup_db.py`)

`books.db` içindeki FTS5 ve ikincil indeksler yeniden üretilebildiği için, [backup_db.py](backup_db.py) yalnızca `books` tablosunu dışa aktarıp çok çekirdekli `zstd` ile sıkıştırır (**~%78 boyut tasarrufu**; ör. `19.0 GB` → `4.1 GB`) ve SHA-256 doğrulama dosyası üretir.

```bash
# Kompakt yedek oluştur (backups/books_backup_YYYY-MM-DD.db.zst)
python backup_db.py

# Yedekten geri yükle (tüm indeksler ve FTS5 otomatik yeniden kurulur)
python backup_db.py --restore backups/books_backup_YYYY-MM-DD.db.zst
```

---

## Lisans

[MIT License](LICENSE)
