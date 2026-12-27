# Yerel Mini Kitap ve Makale Arama Motoru (Local Meta-Search App)

Bilgisayarınızda minimum disk alanı kullanarak (kitap dosyalarının kendisini indirmeden, yalnızca **metadata** üzerinden) milyonlarca kayıt arasında milisaniyeler içinde yerel kitap araması ve **OpenAlex API** üzerinden canlı akademik makale araması yapabilen, tamamen yerel (`localhost`) ve açık kaynaklı web uygulaması.

> **Ücretsiz ve Açık Kullanım:** Bu proje **MIT Lisansı** ile tamamen **ücretsiz** ve herkese açık olarak sunulmaktadır. Projeyi kendi bilgisayarınızda çalıştırabilir, kopyalayabilir ve dilediğiniz gibi geliştirebilirsiniz.

---

## Yapay Zekâ (AI) Şeffaflık Beyanı ve Sorumluluk Reddi

* **Yapay Zekâ ile Hazırlanmıştır:** Bu web uygulamasının backend/frontend yazılım kodu, arayüz tasarımı ve dokümantasyonu **yapay zekâ (AI)** desteğiyle hazırlanmıştır.
* **Yalnızca Metadata İndeksleme:** Bu uygulama herhangi bir kitap, PDF veya telifli eser dosyası **barındırmaz, depolamaz veya dağıtmaz**. Yerel SQLite veritabanı yalnızca bibliyografik üst verileri (başlık, yazar, yıl, dil, format, boyut, MD5) indeksler; akademik makale sekmesi ise açık bibliyografik API olan **OpenAlex** üzerinden canlı arama yapar.
* **Sorumluluk Reddi:** `config.json` ve **Ayarlar** ekranı üzerinden yapılandırılan tüm harici ayna (mirror) adreslerinin seçimi, kullanımı ve ilgili ülkedeki telif hakları ile yerel mevzuata uygunluk sorumluluğu **tamamen kullanıcıya aittir**. Yazılımın kullanımı, harici bağlantılar veya veri doğruluğu konusunda hiçbir hukuki ya da teknik sorumluluk kabul edilmemektedir.
* **Hata ve Öneri Bildirimi:** Karşılaştığınız hata, eksik veya geliştirme önerilerini [GitHub Issues](https://github.com/TeslaReisinFedaisi/local-meta-search/issues) üzerinden paylaşabilirsiniz.

---

## Özellikler

- **SQLite + FTS5 Tam Metin Araması:** Harici veritabanı sunucusu gerektirmez; `external content` FTS5 (`unicode61 remove_diacritics 2`) indeksi ile 3,7 milyondan fazla kitap kaydı içinde milisaniyeler içinde arama yapar.
- **Yüksek Hızlı Streaming Aktarım (`import_libgen.py`):** GB boyutundaki `libgen_compact.sql` MySQL dökümlerini RAM'e tek seferde yüklemeden satır satır okuyarak aktarır; hızlı deneme için `--sample` test modu içerir.
- **Gelişmiş Filtreleme ve Sıralama:** Format (`PDF`, `EPUB`, `DJVU`, `MOBI`, `AZW3`), esnek dil eşleştirmesi (`Turkish`, `English`, `German`, `French`, `Russian` vb.), yayın yılı aralığı (`Min–Max`) ve 5 farklı sıralama (`Alaka Düzeyi`, `En Yeni`, `En Eski`, `En Küçük Boyut`, `En Büyük Boyut`).
- **Canlı Akademik Makale Araması (OpenAlex):** Temizlenmiş saf DOI (`10.xxxx/...`), öncelikli **Açık Erişim PDF (Doğrudan İndir)** butonu, **Google Scholar'da PDF Ara** kısayolu ve 2021 sonrası makaleler için Sci-Hub uyarı ipucu.
- **Ayarlanabilir Ayna Yönetimi & Canlı Durum Kontrolü:** `config.json` adresleri arayüzdeki **Ayarlar** penceresinden düzenlenebilir ve **"Aynaları Test Et"** (`/api/mirrors/check`) butonuyla mevcut ağınızdan erişilebilirlikleri anında kontrol edilebilir.
- **Modern Koyu/Aydınlık Arayüz (Sıfır Build Süreci):** Node.js veya React derlemesi gerektirmez; FastAPI, **Kart** ve **Kompakt Liste (Tablo)** görünümleri sunan saf HTML5 + CSS + Vanilla JS arayüzünü doğrudan servis eder.
- **Güvenli Sorgular:** Tüm SQL sorguları parametreli (`prepared statements`) çalışır ve FTS5 özel karakterleri güvenli biçimde temizlenir.

---

## Proje Yapısı

```text
local-meta-search/
├── app.py               # FastAPI backend, FTS5 arama, OpenAlex ve ayna sağlık kontrolü
├── import_libgen.py     # Streaming MySQL dump -> SQLite + FTS5 dönüştürücü (--sample destekli)
├── config.json          # Özelleştirilebilir kitap ve makale ayna URL şablonları
├── requirements.txt     # Python bağımlılıkları (fastapi, uvicorn, httpx)
├── LICENSE              # MIT Lisansı
├── README.md            # Kurulum, kullanım ve sorumluluk beyanı
├── data/                # libgen_compact.sql dosyasını koyacağınız klasör (git'e eklenmez)
└── static/
    ├── index.html       # Tek sayfalık web arayüzü
    ├── style.css        # Modern koyu/aydınlık tema & responsive özel CSS
    └── app.js           # Arayüz mantığı (Vanilla JavaScript)
```

---

## Kurulum ve Çalıştırma (Adım Adım)

### Gereksinimler
- **Python 3.10+** (SQLite FTS5 desteği standart Python kurulumunda yer alır)

### 1. Depoyu Klonlayın ve Sanal Ortam Oluşturun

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

### 2. Veritabanını (`books.db`) Oluşturun

#### Seçenek A: Hızlı Test Modu (`--sample`)
30 adet örnek kitap (Türkçe ve İngilizce) içeren küçük bir test veritabanı oluşturmak için:
```bash
python import_libgen.py --sample
```

#### Seçenek B: Gerçek `libgen_compact.sql` Dökümünü Aktarma
1. `libgen_compact.sql` (MySQL dump) dosyasını `data/` klasörüne koyun (`data/libgen_compact.sql`).
2. Dönüştürücü scripti çalıştırın:
```bash
python import_libgen.py
```

İsteğe bağlı CLI parametreleri:
```bash
python import_libgen.py --input data/libgen_compact.sql --db books.db --batch-size 50000
```

> Script yalnızca `id`, `title`, `author`, `year`, `language`, `extension`, okunabilir `filesize` ve `md5` alanlarını ayıklar, ardından `title` ve `author` üzerinde FTS5 indeksini oluşturur.

### 3. Uygulamayı Başlatın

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

---

## Ayna (Mirror) Ayarları (`config.json`)

İndirme alan adları zamanla değişebildiği için adresler koda gömülmez. Proje kök dizinindeki `config.json` dosyasını veya arayüzün sağ üstündeki **Ayarlar** butonunu kullanarak düzenleyebilir, **Aynaları Test Et** ile ağ erişimini kontrol edebilirsiniz:

```json
{
  "book_mirrors": [
    "https://libgen.li/ads.php?md5={md5}",
    "https://libgen.gs/ads.php?md5={md5}",
    "https://libgen.la/ads.php?md5={md5}",
    "https://libgen.bz/ads.php?md5={md5}"
  ],
  "scihub_mirrors": [
    "https://sci-hub.se/{doi}",
    "https://libgen.li/index.php?req={doi}"
  ]
}
```

---

## API Uç Noktaları (Endpoints)

| Metot | Yol | Açıklama |
| :--- | :--- | :--- |
| `GET` | `/api/books/search?q=...&ext=...&lang=...&year_from=...&year_to=...&sort=...&page=1` | SQLite FTS5 kitap araması (filtreleme, sıralama, 25'li sayfalama, MD5 araması) |
| `GET` | `/api/papers/search?q=...&page=1` | OpenAlex API üzerinden canlı akademik makale araması (temiz DOI + Açık Erişim PDF) |
| `GET` | `/api/config` | Mevcut `config.json` ayna ayarlarını döndürür |
| `POST` | `/api/config` | `config.json` ayna ayarlarını doğrular ve kaydeder |
| `GET` | `/api/mirrors/check` | Yapılandırılmış aynaların erişilebilirlik durumunu paralel olarak test eder |
| `GET` | `/api/stats` | Toplam kitap sayısını, DB boyutunu ve mevcut dil/format listesini döndürür |

---

## Lisans

[MIT License](LICENSE)
