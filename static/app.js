(() => {
  "use strict";

  const FEATURED_LANGUAGES = [
    { value: "Turkish", label: "Türkçe (Turkish)" },
    { value: "English", label: "İngilizce (English)" },
    { value: "German", label: "Almanca (German)" },
    { value: "French", label: "Fransızca (French)" },
    { value: "Russian", label: "Rusça (Russian)" },
  ];

  const SORT_LABELS = {
    relevance: "Alaka Düzeyi",
    year_desc: "En Yeniye Göre",
    year_asc: "En Eskiye Göre",
    size_asc: "En Küçük Boyut",
    size_desc: "En Büyük Boyut",
  };

  const SOURCE_META = {
    libgen_nonfiction: { label: "LibGen", cls: "source-badge source-libgen" },
    libgen_fiction: { label: "LibGen Fiction", cls: "source-badge source-fiction" },
    zlibrary: { label: "Z-Library", cls: "source-badge source-zlibrary" },
    gutenberg: { label: "Gutenberg", cls: "source-badge source-gutenberg" },
    archive: { label: "Internet Archive", cls: "source-badge source-archive" },
  };

  const state = {
    activeTab: "books", // "books" | "papers"
    viewMode: localStorage.getItem("lms_view_mode") === "table" ? "table" : "card",
    books: {
      query: "",
      source: "all",
      ext: "all",
      lang: "all",
      yearFrom: "",
      yearTo: "",
      sort: "relevance",
      page: 1,
      lastResponse: null,
    },
    papers: {
      query: "",
      page: 1,
      lastResponse: null,
    },
    config: {
      book_mirrors: [],
      zlib_mirrors: [],
      scihub_mirrors: [],
    },
    stats: null,
    isLoading: false,
  };

  // DOM referansları
  const dom = {
    statsPill: document.getElementById("stats-pill"),
    statsText: document.getElementById("stats-text"),
    themeToggle: document.getElementById("theme-toggle"),
    iconSun: document.getElementById("icon-sun"),
    iconMoon: document.getElementById("icon-moon"),
    tabBooks: document.getElementById("tab-books"),
    tabPapers: document.getElementById("tab-papers"),
    searchForm: document.getElementById("search-form"),
    searchInput: document.getElementById("search-input"),
    clearSearchBtn: document.getElementById("clear-search-btn"),
    // Filtreler
    bookFilters: document.getElementById("book-filters"),
    sourceSelect: document.getElementById("source-select"),
    extSelect: document.getElementById("ext-select"),
    langSelect: document.getElementById("lang-select"),
    yearFromInput: document.getElementById("year-from"),
    yearToInput: document.getElementById("year-to"),
    sortSelect: document.getElementById("sort-select"),
    resetFiltersBtn: document.getElementById("reset-filters-btn"),
    activeFilters: document.getElementById("active-filters"),
    // Sonuçlar & Görünüm
    errorBanner: document.getElementById("error-banner"),
    resultsToolbar: document.getElementById("results-toolbar"),
    resultsCount: document.getElementById("results-count"),
    resultsTiming: document.getElementById("results-timing"),
    viewToggle: document.getElementById("view-toggle"),
    viewCardBtn: document.getElementById("view-card-btn"),
    viewTableBtn: document.getElementById("view-table-btn"),
    resultsContainer: document.getElementById("results-container"),
    pagination: document.getElementById("pagination"),
    // Modal
    openSettingsBtn: document.getElementById("open-settings-btn"),
    closeSettingsBtn: document.getElementById("close-settings-btn"),
    cancelSettingsBtn: document.getElementById("cancel-settings-btn"),
    saveSettingsBtn: document.getElementById("save-settings-btn"),
    syncSlumBtn: document.getElementById("sync-slum-btn"),
    checkMirrorsBtn: document.getElementById("check-mirrors-btn"),
    slumStatusText: document.getElementById("slum-status-text"),
    settingsModal: document.getElementById("settings-modal"),
    modalError: document.getElementById("modal-error"),
    bookMirrorsList: document.getElementById("book-mirrors-list"),
    zlibMirrorsList: document.getElementById("zlib-mirrors-list"),
    scihubMirrorsList: document.getElementById("scihub-mirrors-list"),
    addBookMirrorBtn: document.getElementById("add-book-mirror-btn"),
    addZlibMirrorBtn: document.getElementById("add-zlib-mirror-btn"),
    addScihubMirrorBtn: document.getElementById("add-scihub-mirror-btn"),
    toast: document.getElementById("toast"),
  };

  let toastTimer = null;
  let yearDebounceTimer = null;
  let lifecycleWs = null;
  let lifecyclePingTimer = null;
  let isPageUnloading = false;

  // --- Yaşam Döngüsü (Tarayıcı Kapatılınca Yerel Sunucuyu Otomatik Kapatma) ---

  function connectLifecycleSocket() {
    if (isPageUnloading || typeof WebSocket === "undefined") return;
    try {
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const ws = new WebSocket(`${proto}//${window.location.host}/ws/lifecycle`);
      lifecycleWs = ws;

      ws.addEventListener("open", () => {
        clearInterval(lifecyclePingTimer);
        lifecyclePingTimer = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send("ping");
          }
        }, 25000);
      });

      ws.addEventListener("close", () => {
        clearInterval(lifecyclePingTimer);
        if (!isPageUnloading) {
          setTimeout(connectLifecycleSocket, 2000);
        }
      });

      ws.addEventListener("error", () => {
        try {
          ws.close();
        } catch {
          // yoksay
        }
      });
    } catch {
      // yoksay
    }
  }

  function handlePageUnload() {
    isPageUnloading = true;
    clearInterval(lifecyclePingTimer);
    if (lifecycleWs && lifecycleWs.readyState <= WebSocket.OPEN) {
      try {
        lifecycleWs.close(1000, "tab_closed");
      } catch {
        // yoksay
      }
    }
  }

  window.addEventListener("pagehide", handlePageUnload);
  window.addEventListener("beforeunload", handlePageUnload);

  // --- Yardımcılar ---

  function showToast(message) {
    dom.toast.textContent = message;
    dom.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      dom.toast.classList.add("hidden");
    }, 2200);
  }

  function showError(message) {
    if (!message) {
      dom.errorBanner.classList.add("hidden");
      dom.errorBanner.textContent = "";
      return;
    }
    dom.errorBanner.textContent = message;
    dom.errorBanner.classList.remove("hidden");
  }

  function isSafeHttpUrl(url) {
    try {
      const parsed = new URL(url);
      return parsed.protocol === "http:" || parsed.protocol === "https:";
    } catch {
      return false;
    }
  }

  function extractHostLabel(urlTemplate, fallback) {
    try {
      const sample = urlTemplate
        .replace(/\{md5\}/gi, "0000")
        .replace(/\{doi\}/gi, "10.0000")
        .replace(/\{cid\}/gi, "cid");
      const host = new URL(sample).hostname.replace(/^www\./, "");
      return host || fallback;
    } catch {
      return fallback;
    }
  }

  function buildMirrorUrl(template, key, value) {
    const token = `{${key}}`;
    if (!template.includes(token)) {
      return null;
    }
    const built = template.split(token).join(encodeURIComponent(value).replace(/%2F/gi, "/"));
    return isSafeHttpUrl(built) ? built : null;
  }

  async function copyToClipboard(text, label, buttonEl) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      showToast(`${label} kopyalandı ✓`);
      if (buttonEl) {
        const prevText = buttonEl.dataset.origLabel || buttonEl.textContent;
        buttonEl.dataset.origLabel = prevText;
        buttonEl.textContent = "Kopyalandı ✓";
        buttonEl.classList.add("btn-copied");
        clearTimeout(buttonEl._copyTimer);
        buttonEl._copyTimer = setTimeout(() => {
          buttonEl.textContent = prevText;
          buttonEl.classList.remove("btn-copied");
        }, 1700);
      }
    } catch {
      showToast("Kopyalama başarısız oldu.");
    }
  }

  function formatNumber(n) {
    return new Intl.NumberFormat("tr-TR").format(n || 0);
  }

  function getBadgeClass(ext) {
    const clean = (ext || "").toLowerCase();
    if (clean === "pdf") return "badge badge-pdf";
    if (clean === "epub") return "badge badge-epub";
    if (clean === "djvu") return "badge badge-djvu";
    if (clean === "mobi") return "badge badge-mobi";
    if (clean === "azw3") return "badge badge-azw3";
    return "badge badge-other";
  }

  function el(tag, className, textContent) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (textContent !== undefined && textContent !== null) {
      node.textContent = String(textContent);
    }
    return node;
  }

  function getSourceBadge(sourceKey) {
    const info = SOURCE_META[sourceKey] || SOURCE_META.libgen_nonfiction;
    return el("span", info.cls, info.label);
  }

  function createOtherMirrorsDropdown(mirrors, compact = false) {
    const details = el("details", "mirror-dropdown");
    const summary = el(
      "summary",
      compact ? "btn btn-xs btn-backup" : "btn btn-sm btn-backup",
      "Diğer Aynalar ▾"
    );
    details.appendChild(summary);

    const menu = el("div", "mirror-dropdown-menu");
    mirrors.forEach((m) => {
      const item = el("a", "mirror-dropdown-item", m.host);
      item.href = m.href;
      item.target = "_blank";
      item.rel = "noopener noreferrer";
      menu.appendChild(item);
    });
    details.appendChild(menu);

    details.addEventListener("toggle", () => {
      if (!details.open) return;
      document.querySelectorAll("details.mirror-dropdown[open]").forEach((other) => {
        if (other !== details) other.removeAttribute("open");
      });
      const rect = summary.getBoundingClientRect();
      const menuWidth = 175;
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - menuWidth - 8));
      const top = rect.bottom + 6;
      menu.style.left = `${left}px`;
      menu.style.top = `${top}px`;
    });

    return details;
  }

  function getBookMirrorEntries(md5, source) {
    if (!md5) return [];
    const list =
      source === "zlibrary" && state.config.zlib_mirrors.length > 0
        ? state.config.zlib_mirrors
        : state.config.book_mirrors;
    const entries = [];
    list.forEach((tpl, idx) => {
      const href = buildMirrorUrl(tpl, "md5", md5);
      if (!href) return;
      entries.push({
        href,
        host: extractHostLabel(tpl, `Ayna ${idx + 1}`),
      });
    });
    return entries;
  }

  // --- Tema & Görünüm Modu ---

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("lms_theme", theme);
    if (theme === "light") {
      dom.iconSun.classList.add("hidden");
      dom.iconMoon.classList.remove("hidden");
    } else {
      dom.iconSun.classList.remove("hidden");
      dom.iconMoon.classList.add("hidden");
    }
  }

  function initTheme() {
    const saved = localStorage.getItem("lms_theme");
    applyTheme(saved === "light" ? "light" : "dark");
  }

  function applyViewMode(mode) {
    state.viewMode = mode === "table" ? "table" : "card";
    localStorage.setItem("lms_view_mode", state.viewMode);
    dom.viewCardBtn.classList.toggle("active", state.viewMode === "card");
    dom.viewTableBtn.classList.toggle("active", state.viewMode === "table");
    if (state.activeTab === "books" && state.books.lastResponse) {
      renderBookResults(state.books.lastResponse);
    }
  }

  // --- API İstekleri ---

  async function fetchJson(url, options) {
    const resp = await fetch(url, options);
    let data = null;
    try {
      data = await resp.json();
    } catch {
      data = null;
    }
    if (!resp.ok) {
      const msg = (data && data.detail) || `Sunucu hatası (HTTP ${resp.status})`;
      throw new Error(msg);
    }
    return data;
  }

  function updateSlumStatusBanner(res) {
    if (!dom.slumStatusText || !res) return;
    if (res.last_synced_at) {
      const dt = new Date(res.last_synced_at);
      const timeStr = isNaN(dt.getTime())
        ? res.last_synced_at
        : dt.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
      const c = res.counts || {};
      const summary =
        typeof c.book_mirrors === "number"
          ? ` (${c.book_mirrors} kitap, ${c.zlib_mirrors || 0} Z-Lib, ${c.scihub_mirrors || 0} makale)`
          : "";
      dom.slumStatusText.textContent = `Open SLUM senkronize edildi · ${timeStr}${summary}`;
    } else if (res.error) {
      dom.slumStatusText.textContent = `Open SLUM erişilemedi (mevcut ayarlar korunuyor).`;
    }
  }

  async function syncMirrorsFromSlum(force = false) {
    if (force) {
      dom.modalError.classList.add("hidden");
      dom.syncSlumBtn.disabled = true;
      dom.syncSlumBtn.textContent = "SLUM güncelleniyor...";
    }
    try {
      const res = await fetchJson(`/api/mirrors/sync-slum?force=${force ? "true" : "false"}`, {
        method: "POST",
      });
      if (res && res.config) {
        state.config.book_mirrors = Array.isArray(res.config.book_mirrors) ? res.config.book_mirrors : [];
        state.config.zlib_mirrors = Array.isArray(res.config.zlib_mirrors) ? res.config.zlib_mirrors : [];
        state.config.scihub_mirrors = Array.isArray(res.config.scihub_mirrors) ? res.config.scihub_mirrors : [];
      }
      updateSlumStatusBanner(res);

      if (force) {
        renderMirrorEditorLists();
        const c = res.counts || {};
        showToast(
          `SLUM'dan güncel aynalar alındı (${c.book_mirrors || 0} kitap, ${c.zlib_mirrors || 0} Z-Lib, ${c.scihub_mirrors || 0} makale) ✓`
        );
      }

      if (res && res.synced) {
        if (state.activeTab === "books" && state.books.lastResponse) {
          renderBookResults(state.books.lastResponse);
        } else if (state.activeTab === "papers" && state.papers.lastResponse) {
          renderPaperResults(state.papers.lastResponse);
        }
      }
    } catch (err) {
      if (force) {
        dom.modalError.textContent = err.message;
        dom.modalError.classList.remove("hidden");
      }
    } finally {
      if (force) {
        dom.syncSlumBtn.disabled = false;
        dom.syncSlumBtn.textContent = "SLUM'dan Güncelle";
      }
    }
  }

  async function loadConfig() {
    try {
      const cfg = await fetchJson("/api/config");
      state.config.book_mirrors = Array.isArray(cfg.book_mirrors) ? cfg.book_mirrors : [];
      state.config.zlib_mirrors = Array.isArray(cfg.zlib_mirrors) ? cfg.zlib_mirrors : [];
      state.config.scihub_mirrors = Array.isArray(cfg.scihub_mirrors) ? cfg.scihub_mirrors : [];
    } catch (err) {
      showError(`Ayna ayarları okunamadı: ${err.message}`);
    }
  }

  async function loadStats() {
    try {
      const stats = await fetchJson("/api/stats");
      state.stats = stats;

      if (stats.db_exists) {
        dom.statsPill.className = "stats-inline ok";
        dom.statsText.textContent = `${formatNumber(stats.total_books)} kitap · ${stats.db_size}`;
        populateLanguages(stats.languages || []);
      } else {
        dom.statsPill.className = "stats-inline warn";
        dom.statsText.textContent = "books.db bulunamadı";
      }
    } catch {
      dom.statsPill.className = "stats-inline warn";
      dom.statsText.textContent = "Veritabanı okunamadı";
    }
  }

  function populateLanguages(dbLanguages) {
    const current = state.books.lang;
    dom.langSelect.innerHTML = "";

    const allOpt = el("option", null, "Tüm Diller");
    allOpt.value = "all";
    dom.langSelect.appendChild(allOpt);

    const featuredSet = new Set();
    FEATURED_LANGUAGES.forEach((item) => {
      const opt = el("option", null, item.label);
      opt.value = item.value;
      dom.langSelect.appendChild(opt);
      featuredSet.add(item.value.toLowerCase());
    });

    const extras = (dbLanguages || []).filter(
      (lang) => lang && !featuredSet.has(lang.toLowerCase()) && lang.toLowerCase() !== "bilinmiyor"
    );
    if (extras.length > 0) {
      const sep = el("option", null, "──────────");
      sep.disabled = true;
      dom.langSelect.appendChild(sep);
      extras.slice(0, 20).forEach((lang) => {
        const opt = el("option", null, lang);
        opt.value = lang;
        dom.langSelect.appendChild(opt);
      });
    }

    dom.langSelect.value = current || "all";
  }

  // --- Aktif Filtre Etiketleri ---

  function hasActiveBookFilters() {
    const b = state.books;
    return (
      b.source !== "all" ||
      b.ext !== "all" ||
      b.lang !== "all" ||
      b.yearFrom !== "" ||
      b.yearTo !== "" ||
      b.sort !== "relevance"
    );
  }

  function renderActiveFilterPills() {
    const b = state.books;
    const pills = [];

    if (b.source !== "all") {
      const sInfo = SOURCE_META[b.source] || { label: b.source };
      pills.push({
        label: `Kaynak: ${sInfo.label}`,
        onRemove: () => {
          b.source = "all";
          dom.sourceSelect.value = "all";
        },
      });
    }

    if (b.ext !== "all") {
      pills.push({
        label: `Format: ${b.ext.toUpperCase()}`,
        onRemove: () => {
          b.ext = "all";
          dom.extSelect.value = "all";
        },
      });
    }
    if (b.lang !== "all") {
      pills.push({
        label: `Dil: ${b.lang}`,
        onRemove: () => {
          b.lang = "all";
          dom.langSelect.value = "all";
        },
      });
    }
    if (b.yearFrom || b.yearTo) {
      const rangeText = `${b.yearFrom || "..."} – ${b.yearTo || "..."}`;
      pills.push({
        label: `Yıl: ${rangeText}`,
        onRemove: () => {
          b.yearFrom = "";
          b.yearTo = "";
          dom.yearFromInput.value = "";
          dom.yearToInput.value = "";
        },
      });
    }
    if (b.sort !== "relevance") {
      pills.push({
        label: `Sıralama: ${SORT_LABELS[b.sort] || b.sort}`,
        onRemove: () => {
          b.sort = "relevance";
          dom.sortSelect.value = "relevance";
        },
      });
    }

    dom.resetFiltersBtn.disabled = pills.length === 0;
    dom.activeFilters.innerHTML = "";

    if (pills.length === 0) {
      dom.activeFilters.classList.add("hidden");
      return;
    }

    pills.forEach((item) => {
      const chip = el("span", "filter-pill");
      chip.appendChild(document.createTextNode(item.label));
      const xBtn = el("button", "filter-pill-remove", "×");
      xBtn.type = "button";
      xBtn.title = "Filtreyi kaldır";
      xBtn.addEventListener("click", () => {
        item.onRemove();
        state.books.page = 1;
        renderActiveFilterPills();
        runBookSearch();
      });
      chip.appendChild(xBtn);
      dom.activeFilters.appendChild(chip);
    });
    dom.activeFilters.classList.remove("hidden");
  }

  function resetAllBookFilters() {
    state.books.source = "all";
    state.books.ext = "all";
    state.books.lang = "all";
    state.books.yearFrom = "";
    state.books.yearTo = "";
    state.books.sort = "relevance";
    state.books.page = 1;

    dom.sourceSelect.value = "all";
    dom.extSelect.value = "all";
    dom.langSelect.value = "all";
    dom.yearFromInput.value = "";
    dom.yearToInput.value = "";
    dom.sortSelect.value = "relevance";

    renderActiveFilterPills();
    runBookSearch();
  }

  // --- Yükleme & Boş Durum ---

  function renderLoading() {
    dom.resultsToolbar.classList.add("hidden");
    dom.pagination.classList.add("hidden");
    dom.resultsContainer.innerHTML = "";

    if (state.activeTab === "books" && state.viewMode === "table") {
      for (let i = 0; i < 8; i++) {
        dom.resultsContainer.appendChild(el("div", "skeleton-table-row"));
      }
      return;
    }

    for (let i = 0; i < 4; i++) {
      const sk = el("div", "skeleton-card");
      sk.appendChild(el("div", "skeleton-line w-70"));
      sk.appendChild(el("div", "skeleton-line w-40"));
      sk.appendChild(el("div", "skeleton-line w-55"));
      dom.resultsContainer.appendChild(sk);
    }
  }

  function renderEmpty(title, subtitle, showResetBtn = false) {
    dom.resultsContainer.innerHTML = "";
    const box = el("div", "empty-state");

    const iconWrap = el("div", "empty-icon");
    iconWrap.innerHTML =
      '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>';
    box.appendChild(iconWrap);

    box.appendChild(el("h3", null, title));
    box.appendChild(el("p", null, subtitle));

    if (showResetBtn) {
      const actionWrap = el("div", "empty-actions");
      const btn = el("button", "btn btn-secondary btn-sm", "Filtreleri Temizle");
      btn.type = "button";
      btn.addEventListener("click", resetAllBookFilters);
      actionWrap.appendChild(btn);
      box.appendChild(actionWrap);
    }

    dom.resultsContainer.appendChild(box);
  }

  // --- Kitap Araması ve Render ---

  async function runBookSearch() {
    state.isLoading = true;
    showError("");
    renderLoading();

    const params = new URLSearchParams({
      q: state.books.query,
      source: state.books.source,
      ext: state.books.ext,
      lang: state.books.lang,
      sort: state.books.sort,
      page: String(state.books.page),
    });
    if (state.books.yearFrom) params.set("year_from", state.books.yearFrom);
    if (state.books.yearTo) params.set("year_to", state.books.yearTo);

    try {
      const data = await fetchJson(`/api/books/search?${params.toString()}`);
      state.books.lastResponse = data;
      renderBookResults(data);
    } catch (err) {
      dom.resultsContainer.innerHTML = "";
      dom.resultsToolbar.classList.add("hidden");
      dom.pagination.classList.add("hidden");
      showError(err.message);
      renderEmpty(
        "Yerel kitap veritabanına ulaşılamadı",
        "Hızlıca test etmek için proje klasöründe 'python import_libgen.py --sample' komutunu çalıştırıp sayfayı yenileyin."
      );
    } finally {
      state.isLoading = false;
    }
  }

  function renderBookResults(data) {
    dom.resultsContainer.innerHTML = "";
    dom.viewToggle.classList.remove("hidden");

    if (!data || !data.items || data.items.length === 0) {
      dom.resultsToolbar.classList.add("hidden");
      dom.pagination.classList.add("hidden");
      renderEmpty(
        "Eşleşen kitap bulunamadı",
        "Farklı anahtar kelimeler deneyebilir veya seçili format, dil ve yıl filtrelerini gevşetebilirsiniz.",
        hasActiveBookFilters()
      );
      return;
    }

    dom.resultsToolbar.classList.remove("hidden");
    const countText = data.query
      ? `"${data.query}" için ${formatNumber(data.total)} sonuç bulundu`
      : `${formatNumber(data.total)} sonuç bulundu`;
    dom.resultsCount.textContent = countText;

    const timingParts = [];
    if (data.source === "gutenberg") {
      timingParts.push("Gutendex Canlı API");
    } else if (data.source === "archive") {
      timingParts.push("Internet Archive Canlı API");
    } else {
      timingParts.push("FTS5");
      const lc = data.live_counts || {};
      if (lc.gutenberg > 0) timingParts.push(`+${lc.gutenberg} Gutenberg`);
      if (lc.archive > 0) timingParts.push(`+${lc.archive} Archive`);
    }
    timingParts.push(`${data.elapsed_ms} ms`);
    dom.resultsTiming.textContent = timingParts.join(" · ");

    if (state.viewMode === "table") {
      renderBookTable(data.items);
    } else {
      renderBookCards(data.items);
    }

    renderPagination(data.page, data.total_pages);
  }

  function renderBookCards(items) {
    const fragment = document.createDocumentFragment();
    items.forEach((book) => {
      const card = el("article", "card");

      const top = el("div", "card-top");
      const titleGroup = el("div");
      titleGroup.appendChild(el("h3", "card-title", book.title));
      titleGroup.appendChild(el("p", "card-author", book.author || "Bilinmeyen Yazar"));
      top.appendChild(titleGroup);

      const badgesWrap = el("div", "card-badges");
      badgesWrap.appendChild(getSourceBadge(book.source));
      badgesWrap.appendChild(el("span", getBadgeClass(book.extension), book.extension || "?"));
      top.appendChild(badgesWrap);
      card.appendChild(top);

      const meta = el("div", "card-meta");
      if (book.year) meta.appendChild(el("span", "meta-badge", `Yıl: ${book.year}`));
      if (book.language) meta.appendChild(el("span", "meta-badge", book.language));
      if (book.filesize) meta.appendChild(el("span", "meta-badge", book.filesize));
      card.appendChild(meta);

      const actions = el("div", "card-actions");
      const isLiveOpenSource = book.source === "gutenberg" || book.source === "archive";

      if (isLiveOpenSource) {
        const extra = Array.isArray(book.extra_links) ? book.extra_links : [];
        if (extra.length > 0) {
          extra.forEach((lnk, idx) => {
            if (!lnk || !isSafeHttpUrl(lnk.url)) return;
            const cls =
              idx === 0
                ? book.source === "gutenberg"
                  ? "btn btn-sm btn-oa-primary"
                  : "btn btn-sm btn-scihub"
                : "btn btn-xs btn-backup";
            const a = el("a", cls, lnk.label || "Aç / İndir");
            a.href = lnk.url;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            actions.appendChild(a);
          });
        } else if (book.direct_url && isSafeHttpUrl(book.direct_url)) {
          const a = el(
            "a",
            "btn btn-sm btn-oa-primary",
            book.source === "gutenberg" ? "Doğrudan İndir" : "Archive.org'da Oku / İndir"
          );
          a.href = book.direct_url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          actions.appendChild(a);
        }
      } else {
        const mirrors = getBookMirrorEntries(book.md5, book.source);
        if (mirrors.length > 0 && book.md5) {
          // Akıllı yönlendirme ana İndir butonu (/api/download/{md5})
          const dlQuery = book.source === "zlibrary" ? "?source=zlibrary" : "";
          const smartLink = el("a", "btn btn-sm btn-download-primary", "İndir");
          smartLink.href = `/api/download/${encodeURIComponent(book.md5)}${dlQuery}`;
          smartLink.target = "_blank";
          smartLink.rel = "noopener noreferrer";
          smartLink.title = "Akıllı yönlendirme — en hızlı çalışan aynaya otomatik yönlendirir";
          actions.appendChild(smartLink);

          // Diğer Aynalar açılır menüsü (tüm aynalar tek tek seçilebilir)
          actions.appendChild(createOtherMirrorsDropdown(mirrors, false));
        } else {
          const hintBtn = el("button", "btn btn-sm btn-ghost", "Ayna Yapılandır");
          hintBtn.type = "button";
          hintBtn.addEventListener("click", openSettingsModal);
          actions.appendChild(hintBtn);
        }

        if (book.md5) {
          const copyBtn = el("button", "btn btn-xs btn-secondary", "MD5 Kopyala");
          copyBtn.type = "button";
          copyBtn.addEventListener("click", () => copyToClipboard(book.md5, "MD5", copyBtn));
          actions.appendChild(copyBtn);

          actions.appendChild(el("span", "md5-code", book.md5));
        }
      }

      card.appendChild(actions);
      fragment.appendChild(card);
    });

    dom.resultsContainer.appendChild(fragment);
  }

  function renderBookTable(items) {
    const wrap = el("div", "table-wrap");
    const table = el("table", "books-table");

    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    ["Kitap / Yazar", "Yıl", "Dil", "Format", "Boyut", "İşlemler"].forEach((col) => {
      headRow.appendChild(el("th", null, col));
    });
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    items.forEach((book) => {
      const tr = document.createElement("tr");

      // Başlık & Yazar + Kaynak Rozeti
      const tdTitle = document.createElement("td");
      const titleRow = el("div", "table-title-row");
      titleRow.appendChild(el("div", "table-title", book.title));
      titleRow.appendChild(getSourceBadge(book.source));
      tdTitle.appendChild(titleRow);
      tdTitle.appendChild(el("div", "table-author", book.author || "Bilinmeyen Yazar"));
      tr.appendChild(tdTitle);

      // Yıl
      tr.appendChild(el("td", "table-nowrap", book.year || "—"));

      // Dil
      tr.appendChild(el("td", "table-nowrap", book.language || "—"));

      // Format
      const tdExt = document.createElement("td");
      tdExt.appendChild(el("span", getBadgeClass(book.extension), book.extension || "?"));
      tr.appendChild(tdExt);

      // Boyut
      tr.appendChild(el("td", "table-nowrap", book.filesize || "—"));

      // İşlemler
      const tdActions = document.createElement("td");
      const actRow = el("div", "table-actions");
      const isLiveOpenSource = book.source === "gutenberg" || book.source === "archive";

      if (isLiveOpenSource) {
        if (book.direct_url && isSafeHttpUrl(book.direct_url)) {
          const a = el(
            "a",
            book.source === "gutenberg" ? "btn btn-xs btn-oa-primary" : "btn btn-xs btn-scihub",
            book.source === "gutenberg" ? "İndir" : "Oku / İndir"
          );
          a.href = book.direct_url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          actRow.appendChild(a);
        }
      } else {
        const mirrors = getBookMirrorEntries(book.md5, book.source);
        if (mirrors.length > 0 && book.md5) {
          const dlQuery = book.source === "zlibrary" ? "?source=zlibrary" : "";
          const smartLink = el("a", "btn btn-xs btn-download-primary", "İndir");
          smartLink.href = `/api/download/${encodeURIComponent(book.md5)}${dlQuery}`;
          smartLink.target = "_blank";
          smartLink.rel = "noopener noreferrer";
          smartLink.title = "Akıllı yönlendirme — en hızlı çalışan aynaya gider";
          actRow.appendChild(smartLink);

          actRow.appendChild(createOtherMirrorsDropdown(mirrors, true));
        }

        if (book.md5) {
          const copyBtn = el("button", "btn btn-xs btn-secondary", "MD5");
          copyBtn.type = "button";
          copyBtn.title = `MD5 Kopyala (${book.md5})`;
          copyBtn.addEventListener("click", () => copyToClipboard(book.md5, "MD5", copyBtn));
          actRow.appendChild(copyBtn);
        }
      }

      tdActions.appendChild(actRow);
      tr.appendChild(tdActions);
      tbody.appendChild(tr);
    });

    table.appendChild(tbody);
    wrap.appendChild(table);
    dom.resultsContainer.appendChild(wrap);
  }

  // --- Akademik Makale (OpenAlex) Araması ve Render ---

  async function runPaperSearch() {
    const q = state.papers.query.trim();
    showError("");

    if (!q) {
      dom.resultsToolbar.classList.add("hidden");
      dom.pagination.classList.add("hidden");
      renderEmpty(
        "OpenAlex üzerinde akademik makale arayın",
        "Araştırma konusu, makale başlığı veya yazar adı yazıp Enter'a basın (örn: 'cognitive load', 'attention is all you need', 'CRISPR')."
      );
      return;
    }

    state.isLoading = true;
    renderLoading();

    const params = new URLSearchParams({
      q,
      page: String(state.papers.page),
    });

    try {
      const data = await fetchJson(`/api/papers/search?${params.toString()}`);
      state.papers.lastResponse = data;
      renderPaperResults(data);
    } catch (err) {
      dom.resultsContainer.innerHTML = "";
      dom.resultsToolbar.classList.add("hidden");
      dom.pagination.classList.add("hidden");
      showError(err.message);
      renderEmpty(
        "OpenAlex makale araması başarısız oldu",
        "İnternet bağlantınızı kontrol edip tekrar deneyebilirsiniz."
      );
    } finally {
      state.isLoading = false;
    }
  }

  function renderPaperResults(data) {
    dom.resultsContainer.innerHTML = "";
    dom.viewToggle.classList.add("hidden");

    if (!data || !data.items || data.items.length === 0) {
      dom.resultsToolbar.classList.add("hidden");
      dom.pagination.classList.add("hidden");
      renderEmpty(
        "Eşleşen akademik makale bulunamadı",
        "Sorguyu İngilizce akademik anahtar kelimelerle veya daha genel terimlerle yeniden deneyin."
      );
      return;
    }

    dom.resultsToolbar.classList.remove("hidden");
    dom.resultsCount.textContent = `"${data.query}" için ${formatNumber(data.total)} makale bulundu`;
    dom.resultsTiming.textContent = `OpenAlex · ${data.elapsed_ms} ms`;

    const fragment = document.createDocumentFragment();
    data.items.forEach((paper) => {
      const card = el("article", "card");

      const top = el("div", "card-top");
      const titleGroup = el("div");
      titleGroup.appendChild(el("h3", "card-title", paper.title));

      let authorsText = "Bilinmeyen Yazar";
      if (paper.authors && paper.authors.length > 0) {
        authorsText = paper.authors.join(", ");
        if (paper.authors_total > paper.authors.length) {
          authorsText += ` (+${paper.authors_total - paper.authors.length} yazar)`;
        }
      }
      titleGroup.appendChild(el("p", "card-author", authorsText));
      top.appendChild(titleGroup);

      if (paper.oa_pdf_url) {
        top.appendChild(el("span", "badge badge-epub", "Açık Erişim"));
      }
      card.appendChild(top);

      const meta = el("div", "card-meta");
      if (paper.year) meta.appendChild(el("span", "meta-badge", `Yıl: ${paper.year}`));
      if (paper.venue) meta.appendChild(el("span", "meta-badge", paper.venue));
      if (typeof paper.cited_by_count === "number") {
        meta.appendChild(el("span", "meta-badge", `Atıf: ${formatNumber(paper.cited_by_count)}`));
      }
      card.appendChild(meta);

      const actions = el("div", "card-actions");

      // 1. Öncelikli yeşil Açık Erişim PDF butonu
      if (paper.oa_pdf_url && isSafeHttpUrl(paper.oa_pdf_url)) {
        const oaBtn = el("a", "btn btn-sm btn-oa-primary", "Açık Erişim PDF (Doğrudan İndir)");
        oaBtn.href = paper.oa_pdf_url;
        oaBtn.target = "_blank";
        oaBtn.rel = "noopener noreferrer";
        actions.appendChild(oaBtn);
      }

      // 2. Google Scholar'da PDF Ara
      const scholarQuery = paper.doi ? paper.doi : paper.title;
      if (scholarQuery) {
        const scholarBtn = el("a", "btn btn-sm btn-scholar", "Google Scholar'da PDF Ara");
        scholarBtn.href = `https://scholar.google.com/scholar?q=${encodeURIComponent(scholarQuery)}`;
        scholarBtn.target = "_blank";
        scholarBtn.rel = "noopener noreferrer";
        actions.appendChild(scholarBtn);
      }

      // 3. Sci-Hub & Anna's Archive SciDB (Akıllı Yönlendirme + Diğer Aynalar)
      if (paper.doi) {
        const isPost2021 = typeof paper.year === "number" && paper.year >= 2021;
        const paperMirrors = [];
        let hasScihubMirror = false;

        state.config.scihub_mirrors.forEach((tpl, idx) => {
          const href = buildMirrorUrl(tpl, "doi", paper.doi);
          if (!href) return;
          const hostLabel = extractHostLabel(tpl, `Ayna ${idx + 1}`);
          if (hostLabel.toLowerCase().includes("sci-hub")) {
            hasScihubMirror = true;
          }
          paperMirrors.push({ href, host: hostLabel });
        });

        if (paperMirrors.length > 0) {
          const smartPaperBtn = el("a", "btn btn-sm btn-scihub", "Sci-Hub / SciDB İndir");
          smartPaperBtn.href = `/api/paper/download?doi=${encodeURIComponent(paper.doi)}`;
          smartPaperBtn.target = "_blank";
          smartPaperBtn.rel = "noopener noreferrer";
          smartPaperBtn.title = isPost2021
            ? "2021 sonrası makaleler Sci-Hub'da bulunmayabilir — Diğer Aynalar menüsünden Anna's Archive SciDB'yi seçebilirsiniz"
            : "Akıllı yönlendirme — en hızlı çalışan DOI aynasına (veya ilk aynaya) yönlendirir";
          actions.appendChild(smartPaperBtn);

          actions.appendChild(createOtherMirrorsDropdown(paperMirrors, true));
        }

        if (hasScihubMirror && isPost2021) {
          const warnHint = el("span", "scihub-warn-hint", "⚠ 2021+ (SciDB önerilir)");
          warnHint.title =
            "2021 sonrası makaleler Sci-Hub'da bulunmayabilir; Diğer Aynalar menüsünden annas-archive SciDB kullanabilirsiniz";
          actions.appendChild(warnHint);
        }

        const copyDoiBtn = el("button", "btn btn-xs btn-secondary", "DOI Kopyala");
        copyDoiBtn.type = "button";
        copyDoiBtn.addEventListener("click", () => copyToClipboard(paper.doi, "DOI", copyDoiBtn));
        actions.appendChild(copyDoiBtn);

        if (paper.doi_url && isSafeHttpUrl(paper.doi_url)) {
          const doiLink = el("a", "btn btn-xs btn-ghost", "doi.org");
          doiLink.href = paper.doi_url;
          doiLink.target = "_blank";
          doiLink.rel = "noopener noreferrer";
          actions.appendChild(doiLink);
        }

        actions.appendChild(el("span", "md5-code", `DOI: ${paper.doi}`));
      } else {
        actions.appendChild(el("span", "muted", "DOI kaydı bulunmuyor"));
      }

      card.appendChild(actions);
      fragment.appendChild(card);
    });

    dom.resultsContainer.appendChild(fragment);
    renderPagination(data.page, data.total_pages);
  }

  // --- Numaralı Sayfalama ---

  function buildPageNumbers(current, total) {
    if (total <= 7) {
      return Array.from({ length: total }, (_, i) => i + 1);
    }
    const pages = [1];
    const start = Math.max(2, current - 1);
    const end = Math.min(total - 1, current + 1);

    if (start > 2) pages.push("...");
    for (let p = start; p <= end; p++) pages.push(p);
    if (end < total - 1) pages.push("...");
    pages.push(total);
    return pages;
  }

  function goToPage(targetPage) {
    if (state.activeTab === "books") {
      state.books.page = targetPage;
      runBookSearch();
    } else {
      state.papers.page = targetPage;
      runPaperSearch();
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function renderPagination(currentPage, totalPages) {
    dom.pagination.innerHTML = "";
    if (!totalPages || totalPages <= 1) {
      dom.pagination.classList.add("hidden");
      return;
    }

    dom.pagination.classList.remove("hidden");

    const prevBtn = el("button", "page-btn", "← Önceki");
    prevBtn.type = "button";
    prevBtn.disabled = currentPage <= 1;
    prevBtn.addEventListener("click", () => goToPage(currentPage - 1));
    dom.pagination.appendChild(prevBtn);

    buildPageNumbers(currentPage, totalPages).forEach((entry) => {
      if (entry === "...") {
        dom.pagination.appendChild(el("span", "page-ellipsis", "…"));
        return;
      }
      const btn = el("button", entry === currentPage ? "page-btn active" : "page-btn", formatNumber(entry));
      btn.type = "button";
      btn.disabled = entry === currentPage;
      btn.addEventListener("click", () => goToPage(entry));
      dom.pagination.appendChild(btn);
    });

    const nextBtn = el("button", "page-btn", "Sonraki →");
    nextBtn.type = "button";
    nextBtn.disabled = currentPage >= totalPages;
    nextBtn.addEventListener("click", () => goToPage(currentPage + 1));
    dom.pagination.appendChild(nextBtn);
  }

  // --- Sekme Değişimi ---

  function switchTab(tab) {
    if (state.activeTab === tab) return;
    state.activeTab = tab;
    showError("");

    const isBooks = tab === "books";
    dom.tabBooks.classList.toggle("active", isBooks);
    dom.tabBooks.setAttribute("aria-selected", String(isBooks));
    dom.tabPapers.classList.toggle("active", !isBooks);
    dom.tabPapers.setAttribute("aria-selected", String(!isBooks));

    dom.bookFilters.classList.toggle("hidden", !isBooks);

    if (isBooks) {
      dom.searchInput.placeholder = "Kitap adı, yazar veya 32 karakter MD5 ara... (kısayol: /)";
      dom.searchInput.value = state.books.query;
      toggleClearButton();
      if (state.books.lastResponse) {
        renderBookResults(state.books.lastResponse);
      } else {
        runBookSearch();
      }
    } else {
      dom.searchInput.placeholder = "Akademik makale başlığı, konu veya yazar ara (OpenAlex)...";
      dom.searchInput.value = state.papers.query;
      toggleClearButton();
      if (state.papers.lastResponse) {
        renderPaperResults(state.papers.lastResponse);
      } else {
        runPaperSearch();
      }
    }
  }

  function toggleClearButton() {
    dom.clearSearchBtn.classList.toggle("hidden", dom.searchInput.value.length === 0);
  }

  // --- Ayarlar Modalı ---

  function createMirrorInputRow(value, placeholder) {
    const row = el("div", "mirror-row");
    const main = el("div", "mirror-row-main");
    const input = document.createElement("input");
    input.type = "url";
    input.value = value || "";
    input.placeholder = placeholder;

    const removeBtn = el("button", "remove-row-btn", "✕");
    removeBtn.type = "button";
    removeBtn.title = "Bu aynayı kaldır";
    removeBtn.addEventListener("click", () => row.remove());

    const statusBadge = el("span", "mirror-status hidden", "");
    input.addEventListener("input", () => {
      statusBadge.className = "mirror-status hidden";
      statusBadge.textContent = "";
    });

    main.appendChild(input);
    main.appendChild(removeBtn);
    row.appendChild(main);
    row.appendChild(statusBadge);
    return row;
  }

  function renderMirrorEditorLists() {
    dom.bookMirrorsList.innerHTML = "";
    const bookList = state.config.book_mirrors.length > 0 ? state.config.book_mirrors : [""];
    bookList.forEach((url) => {
      dom.bookMirrorsList.appendChild(
        createMirrorInputRow(url, "https://libgen.li/ads.php?md5={md5}")
      );
    });

    dom.zlibMirrorsList.innerHTML = "";
    const zlibList = state.config.zlib_mirrors.length > 0 ? state.config.zlib_mirrors : [""];
    zlibList.forEach((url) => {
      dom.zlibMirrorsList.appendChild(
        createMirrorInputRow(url, "https://annas-archive.org/md5/{md5}")
      );
    });

    dom.scihubMirrorsList.innerHTML = "";
    const sciList = state.config.scihub_mirrors.length > 0 ? state.config.scihub_mirrors : [""];
    sciList.forEach((url) => {
      dom.scihubMirrorsList.appendChild(
        createMirrorInputRow(url, "https://sci-hub.se/{doi}")
      );
    });
  }

  function applyMirrorCheckStatus(container, results) {
    const byTemplate = new Map();
    (results || []).forEach((item) => {
      if (item && item.template) byTemplate.set(item.template.trim(), item);
    });

    container.querySelectorAll(".mirror-row").forEach((row) => {
      const input = row.querySelector("input");
      const badge = row.querySelector(".mirror-status");
      if (!input || !badge) return;
      const val = input.value.trim();
      if (!val) {
        badge.className = "mirror-status hidden";
        badge.textContent = "";
        return;
      }
      const match = byTemplate.get(val);
      if (!match) {
        badge.className = "mirror-status mirror-status-pending";
        badge.textContent = "Test için önce Kaydet'e basın";
        return;
      }
      if (match.ok) {
        badge.className = "mirror-status mirror-status-ok";
        badge.textContent = `● ${match.message}`;
      } else {
        badge.className = "mirror-status mirror-status-err";
        badge.textContent = `● ${match.message}`;
      }
    });
  }

  async function testMirrors() {
    dom.modalError.classList.add("hidden");
    dom.checkMirrorsBtn.disabled = true;
    const origText = dom.checkMirrorsBtn.textContent;
    dom.checkMirrorsBtn.textContent = "Test ediliyor...";

    [dom.bookMirrorsList, dom.zlibMirrorsList, dom.scihubMirrorsList].forEach((container) => {
      container.querySelectorAll(".mirror-row").forEach((row) => {
        const input = row.querySelector("input");
        const badge = row.querySelector(".mirror-status");
        if (input && badge && input.value.trim()) {
          badge.className = "mirror-status mirror-status-pending";
          badge.textContent = "Kontrol ediliyor...";
        }
      });
    });

    try {
      const data = await fetchJson("/api/mirrors/check");
      applyMirrorCheckStatus(dom.bookMirrorsList, data.book_mirrors);
      applyMirrorCheckStatus(dom.zlibMirrorsList, data.zlib_mirrors);
      applyMirrorCheckStatus(dom.scihubMirrorsList, data.scihub_mirrors);
    } catch (err) {
      dom.modalError.textContent = `Ayna testi başarısız oldu: ${err.message}`;
      dom.modalError.classList.remove("hidden");
    } finally {
      dom.checkMirrorsBtn.disabled = false;
      dom.checkMirrorsBtn.textContent = origText;
    }
  }

  function openSettingsModal() {
    dom.modalError.classList.add("hidden");
    dom.modalError.textContent = "";
    renderMirrorEditorLists();
    dom.settingsModal.classList.remove("hidden");
  }

  function closeSettingsModal() {
    dom.settingsModal.classList.add("hidden");
  }

  function collectMirrorInputs(container) {
    return Array.from(container.querySelectorAll("input"))
      .map((inp) => inp.value.trim())
      .filter((v) => v.length > 0);
  }

  async function saveSettings() {
    dom.modalError.classList.add("hidden");
    const bookMirrors = collectMirrorInputs(dom.bookMirrorsList);
    const zlibMirrors = collectMirrorInputs(dom.zlibMirrorsList);
    const scihubMirrors = collectMirrorInputs(dom.scihubMirrorsList);

    dom.saveSettingsBtn.disabled = true;
    try {
      const res = await fetchJson("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          book_mirrors: bookMirrors,
          zlib_mirrors: zlibMirrors,
          scihub_mirrors: scihubMirrors,
        }),
      });
      state.config = res.config;
      closeSettingsModal();
      showToast("Ayna ayarları config.json dosyasına kaydedildi ✓");

      if (state.activeTab === "books" && state.books.lastResponse) {
        renderBookResults(state.books.lastResponse);
      } else if (state.activeTab === "papers" && state.papers.lastResponse) {
        renderPaperResults(state.papers.lastResponse);
      }
    } catch (err) {
      dom.modalError.textContent = err.message;
      dom.modalError.classList.remove("hidden");
    } finally {
      dom.saveSettingsBtn.disabled = false;
    }
  }

  // --- Olay Dinleyicileri ---

  function triggerBookFilterUpdate() {
    state.books.page = 1;
    renderActiveFilterPills();
    runBookSearch();
  }

  function bindEvents() {
    dom.themeToggle.addEventListener("click", () => {
      const current = document.documentElement.getAttribute("data-theme");
      applyTheme(current === "dark" ? "light" : "dark");
    });

    dom.tabBooks.addEventListener("click", () => switchTab("books"));
    dom.tabPapers.addEventListener("click", () => switchTab("papers"));

    dom.viewCardBtn.addEventListener("click", () => applyViewMode("card"));
    dom.viewTableBtn.addEventListener("click", () => applyViewMode("table"));

    dom.searchInput.addEventListener("input", toggleClearButton);

    dom.clearSearchBtn.addEventListener("click", () => {
      dom.searchInput.value = "";
      toggleClearButton();
      dom.searchInput.focus();
      if (state.activeTab === "books") {
        state.books.query = "";
        state.books.page = 1;
        runBookSearch();
      } else {
        state.papers.query = "";
        state.papers.page = 1;
        state.papers.lastResponse = null;
        runPaperSearch();
      }
    });

    dom.searchForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const q = dom.searchInput.value.trim();
      if (state.activeTab === "books") {
        state.books.query = q;
        state.books.page = 1;
        runBookSearch();
      } else {
        state.papers.query = q;
        state.papers.page = 1;
        runPaperSearch();
      }
    });

    // Gelişmiş filtreler (değişince otomatik arama)
    dom.sourceSelect.addEventListener("change", () => {
      state.books.source = dom.sourceSelect.value;
      triggerBookFilterUpdate();
    });

    dom.extSelect.addEventListener("change", () => {
      state.books.ext = dom.extSelect.value;
      triggerBookFilterUpdate();
    });

    dom.langSelect.addEventListener("change", () => {
      state.books.lang = dom.langSelect.value;
      triggerBookFilterUpdate();
    });

    dom.sortSelect.addEventListener("change", () => {
      state.books.sort = dom.sortSelect.value;
      triggerBookFilterUpdate();
    });

    const handleYearInput = () => {
      clearTimeout(yearDebounceTimer);
      yearDebounceTimer = setTimeout(() => {
        const yf = dom.yearFromInput.value.trim();
        const yt = dom.yearToInput.value.trim();
        if (yf !== state.books.yearFrom || yt !== state.books.yearTo) {
          state.books.yearFrom = yf;
          state.books.yearTo = yt;
          triggerBookFilterUpdate();
        }
      }, 450);
    };

    dom.yearFromInput.addEventListener("input", handleYearInput);
    dom.yearToInput.addEventListener("input", handleYearInput);
    dom.resetFiltersBtn.addEventListener("click", resetAllBookFilters);

    // Tablodaki açık yedek ayna menüsünü dışarı tıklayınca veya kaydırınca kapat
    document.addEventListener("click", (e) => {
      document.querySelectorAll("details.mirror-dropdown[open]").forEach((d) => {
        if (!d.contains(e.target)) d.removeAttribute("open");
      });
    });
    window.addEventListener(
      "scroll",
      () => {
        document.querySelectorAll("details.mirror-dropdown[open]").forEach((d) => {
          d.removeAttribute("open");
        });
      },
      { passive: true }
    );

    // Modal
    dom.openSettingsBtn.addEventListener("click", openSettingsModal);
    dom.closeSettingsBtn.addEventListener("click", closeSettingsModal);
    dom.cancelSettingsBtn.addEventListener("click", closeSettingsModal);
    dom.saveSettingsBtn.addEventListener("click", saveSettings);
    dom.syncSlumBtn.addEventListener("click", () => syncMirrorsFromSlum(true));
    dom.checkMirrorsBtn.addEventListener("click", testMirrors);

    dom.addBookMirrorBtn.addEventListener("click", () => {
      dom.bookMirrorsList.appendChild(
        createMirrorInputRow("", "https://libgen.li/ads.php?md5={md5}")
      );
    });

    dom.addZlibMirrorBtn.addEventListener("click", () => {
      dom.zlibMirrorsList.appendChild(
        createMirrorInputRow("", "https://annas-archive.org/md5/{md5}")
      );
    });

    dom.addScihubMirrorBtn.addEventListener("click", () => {
      dom.scihubMirrorsList.appendChild(
        createMirrorInputRow("", "https://sci-hub.se/{doi}")
      );
    });

    dom.settingsModal.addEventListener("click", (e) => {
      if (e.target === dom.settingsModal) closeSettingsModal();
    });

    // Klavye kısayolları
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !dom.settingsModal.classList.contains("hidden")) {
        closeSettingsModal();
        return;
      }
      if (
        e.key === "/" &&
        document.activeElement !== dom.searchInput &&
        dom.settingsModal.classList.contains("hidden") &&
        !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)
      ) {
        e.preventDefault();
        dom.searchInput.focus();
      }
    });
  }

  // --- Başlatma ---

  async function init() {
    connectLifecycleSocket();
    initTheme();
    applyViewMode(state.viewMode);
    renderActiveFilterPills();
    bindEvents();
    await Promise.all([loadConfig(), loadStats()]);
    // Site her açıldığında Open SLUM üzerinden bir kez otomatik ayna kontrolü/güncellemesi yap
    syncMirrorsFromSlum(false);
    await runBookSearch();
  }

  init();
})();
