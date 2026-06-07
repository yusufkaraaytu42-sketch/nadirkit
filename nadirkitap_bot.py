#!/usr/bin/env python3
"""
NadirKitap.com Fiyat Karşılaştırma Botu (Gelişmiş ISBN ve Açık Artırma Yöntemi)
Bu bot, bir kitabın ISBN'sini bularak tüm satıcılar arasında en ucuz fiyatı ve linki getirir.
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
import threading
import os
import re
import time
import webbrowser
from datetime import datetime

# ================= RENKLER (Arayüz teması) =================
BG_DARK      = "#0d1117"
BG_CARD      = "#161b22"
BG_HOVER     = "#1f2937"
ACCENT       = "#f97316"
ACCENT_DARK  = "#c2410c"
TEXT_PRI     = "#f0f6fc"
TEXT_MUT     = "#8b949e"
SUCCESS      = "#22c55e"
ERROR_COL    = "#ef4444"
BORDER       = "#30363d"


# ================= YARDIMCI AYRIŞTIRICILAR =================

PRODUCT_URL_RE = re.compile(
    r"^https://www\.nadirkitap\.com/[^/?#]+(?:kitap|dergi|efemera|obje|plak|film|muzik|sanat)?\d+\.html$",
    re.IGNORECASE,
)
PRICE_RE = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d{3})*(?:,\d{2})|\d+(?:,\d{2})|\d+(?:\.\d{2}))\s*(?:TL|₺)", re.IGNORECASE)


def normalize_nadirkitap_url(href):
    """Göreli NadirKitap ürün linklerini mutlak URL'ye çevirir."""
    if not href:
        return None
    href = href.strip()
    if href.startswith("//"):
        href = "https:" + href
    elif href.startswith("/"):
        href = "https://www.nadirkitap.com" + href
    elif not href.startswith("http"):
        href = "https://www.nadirkitap.com/" + href.lstrip("/")
    return href.split("#", 1)[0]


def parse_price_values(text):
    """Türkçe fiyat metinlerinden sayısal TL değerlerini döndürür."""
    prices = []
    for match in PRICE_RE.finditer(text or ""):
        raw = match.group(1)
        cleaned = raw.replace(".", "").replace(",", ".") if "," in raw else raw
        try:
            prices.append(float(cleaned))
        except ValueError:
            continue
    return prices


def is_product_url(url):
    """Arama sonuçlarındaki ürün detay URL'lerini kategori/yardım linklerinden ayırır."""
    return bool(url and PRODUCT_URL_RE.match(url))


def clean_title(text, fallback):
    """Ürün başlığı olarak gösterilmeye uygun kısa metni seçer."""
    title = re.sub(r"\s+", " ", (text or "")).strip()
    if not title or title.lower() == "sepete ekle" or PRICE_RE.fullmatch(title):
        title = fallback
    return title[:100]


def collect_product_candidates(page):
    """
    Güncel NadirKitap arama sayfasından ürün linklerini ve yakındaki fiyat metnini toplar.
    Site artık ürünleri /kitap/ yolu altında değil, kökte *kitap123.html veya
    *dergi123.html biçiminde yayınladığı için eski seçicilerin yanında bu
    genel HTML desenini de destekler.
    """
    candidates = page.evaluate(
        r"""() => {
            const priceRe = /(?:\d{1,3}(?:\.\d{3})*(?:,\d{2})|\d+(?:,\d{2})|\d+(?:\.\d{2}))\s*(?:TL|₺)/i;
            const productRe = /^https:\/\/www\.nadirkitap\.com\/[^/?#]+(?:kitap|dergi|efemera|obje|plak|film|muzik|sanat)?\d+\.html$/i;
            const byUrl = new Map();

            for (const a of Array.from(document.querySelectorAll("a[href*='.html']"))) {
                let url;
                try {
                    url = new URL(a.getAttribute("href"), location.href).href.split("#")[0];
                } catch (_) {
                    continue;
                }
                if (!productRe.test(url)) continue;

                let node = a;
                let container = null;
                for (let depth = 0; node && depth < 9; depth += 1, node = node.parentElement) {
                    const txt = node.innerText || "";
                    if (priceRe.test(txt) && txt.length < 2500) {
                        container = node;
                        break;
                    }
                }
                if (!container) continue;

                const titleAnchor = Array.from(container.querySelectorAll("a[href]")).find((candidate) => {
                    let candidateUrl;
                    try {
                        candidateUrl = new URL(candidate.getAttribute("href"), location.href).href.split("#")[0];
                    } catch (_) {
                        return false;
                    }
                    const text = (candidate.innerText || candidate.getAttribute("title") || "").trim();
                    return candidateUrl === url && text && !priceRe.test(text) && text.toLowerCase() !== "sepete ekle";
                });

                const title = titleAnchor
                    ? (titleAnchor.innerText || titleAnchor.getAttribute("title") || "")
                    : (a.innerText || a.getAttribute("title") || "");
                const text = container.innerText || "";

                const current = byUrl.get(url);
                if (!current || (title && title.length > current.title.length) || text.length < current.text.length) {
                    byUrl.set(url, { url, title, text });
                }
            }
            return Array.from(byUrl.values());
        }"""
    )
    return candidates or []

# ================= YENİ Playwright SCRAPER =================

def find_cheapest_by_isbn(browser, main_page_url, log_fn=None):
    """
    Bir ürünün ana sayfasından ISBN'ini bulur, açık artırma sayfasını açar,
    tüm satıcıları tarayarak en ucuz fiyatı ve linki döndürür.
    """
    def log(m):
        if log_fn: log_fn(m)

    log(f"  📖 Ana sayfadan ISBN aranıyor: {main_page_url}")

    # 1. Ana ürün sayfasını aç ve ISBN'i bul
    main_context = browser.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36", locale="tr-TR")
    main_page = main_context.new_page()
    isbn = None

    try:
        main_page.goto(main_page_url, wait_until="domcontentloaded", timeout=15000)
        main_page.wait_for_selector("body", timeout=10000)

        # Sayfadaki tüm metni al ve ISBN/ barkod ara
        content = main_page.inner_text("body")
        # Yaygın barkod/ISBN formatları için regex
        isbn_match = re.search(r'(?:ISBN|Barkod|Barkodu|No|Numarası)[\s:]*([\d\-]+)', content, re.IGNORECASE)
        if not isbn_match:
            isbn_match = re.search(r'\b(?:978[\d\-]{10,13}|979[\d\-]{10,13}|\d{10,13})\b', content)

        if isbn_match:
            isbn = isbn_match.group(1).strip()
            log(f"  🆔 ISBN/Barkod bulundu: {isbn}")
        else:
            log(f"  ⚠️ Sayfada ISBN/Barkod bulunamadı, ilk satıcı linki denenebilir.")
            main_context.close()
            return None, None, None

    except Exception as e:
        log(f"  ❌ Ana sayfa işlenirken hata: {str(e)[:100]}")
        main_context.close()
        return None, None, None

    main_context.close()

    if not isbn:
        return None, None, None

    # 2. ISBN ile açık artırma/teklif sayfasını oluştur
    auction_url = f"https://www.nadirkitap.com/acikartirma.php?isbn={isbn}"
    log(f"  🔗 Açık artırma sayfası açılıyor: {auction_url}")

    # 3. Açık artırma sayfasını aç ve tüm satıcı fiyatlarını topla
    auction_context = browser.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36", locale="tr-TR")
    auction_page = auction_context.new_page()

    best_price = float("inf")
    best_url = None
    best_title = None

    try:
        auction_page.goto(auction_url, wait_until="domcontentloaded", timeout=15000)
        auction_page.wait_for_selector("body", timeout=10000)
        time.sleep(2) # Sayfanın JavaScript ile dolması için kısa bir bekleme

        # Sayfadaki tüm 'urun detay' linklerini ve fiyatları bul
        # Bu linkler 'href' içinde 'kitap/' bulunduran ve muhtemelen satıcıya özel olan linklerdir.
        # NOT: Bu seçici, sitenin güncel HTML yapısına göre ayarlanmalıdır.
        item_links = auction_page.locator("a[href*='/kitap/']")
        count = item_links.count()
        log(f"  📚 Açık artırma sayfasında {count} satıcı bulundu, taranıyor...")

        for i in range(count):
            try:
                # Her bir satır için link ve fiyatı al
                link_element = item_links.nth(i)
                seller_url = link_element.get_attribute("href")
                if seller_url and not seller_url.startswith("http"):
                    seller_url = "https://www.nadirkitap.com" + seller_url

                # Aynı satır veya yakınında fiyatı bul
                # Önce kapsayıcı bir element (td veya div) bulmaya çalış
                parent_row = link_element.locator("xpath=ancestor::tr | ancestor::div[contains(@class, 'item')]").first
                price_text = ""
                if parent_row.count() > 0:
                    # Kapsayıcı içinde fiyat ara
                    price_element = parent_row.locator("[class*='fiyat'], .price, [class*='Price']").first
                    if price_element.count() > 0:
                        price_text = price_element.inner_text()
                else:
                    # Alternatif: Doğrudan link elementinden sonraki kardeşlerde ara
                    sibling_price = link_element.locator("xpath=following-sibling::*[contains(@class, 'fiyat') or contains(@class, 'price')]").first
                    if sibling_price.count() > 0:
                        price_text = sibling_price.inner_text()

                if not price_text:
                    # Sayfanın tamamında regex ile fiyat ara
                    page_content = auction_page.inner_text("body")
                    # Fiyatın linke yakın olup olmadığını kontrol etmek zor, bu nedenle bu yöntem riskli.
                    # Şimdilik geç.

                if price_text:
                    # Fiyatı sayıya çevir
                    cleaned = re.sub(r"[^\d,\.]", "", price_text.replace("\xa0", ""))
                    if "," in cleaned and "." in cleaned:
                        cleaned = cleaned.replace(".", "").replace(",", ".")
                    elif "," in cleaned:
                        cleaned = cleaned.replace(",", ".")
                    try:
                        price = float(cleaned)
                        if price < best_price:
                            best_price = price
                            best_url = seller_url
                            best_title = f"ISBN: {isbn}"
                            log(f"  💰 Yeni en ucuz: {price:.2f} ₺ -> {seller_url[:80]}...")
                    except:
                        pass

            except Exception as e:
                log(f"  ⚠️ Satıcı işlenirken hata: {str(e)[:80]}")

    except Exception as e:
        log(f"  ❌ Açık artırma sayfası işlenirken hata: {str(e)[:100]}")
    finally:
        auction_context.close()

    if best_url:
        return best_url, best_price, best_title
    else:
        # Hiç fiyat bulunamazsa veya açık artırma sayfası çalışmazsa, ana sayfayı döndür.
        log("  ℹ️ Açık artırma sayfasında fiyat bulunamadı, ana sayfa linki döndürülüyor.")
        return main_page_url, None, None


def search_book(browser, query: str, log_fn=None, delay: float = 1.0):
    """
    NadirKitap.com'da arama yapar, sonuç sayfasındaki fiyatları okuyarak
    en ucuz ilanın linkini, fiyatını ve başlığını döndürür.
    """

    def log(m):
        if log_fn:
            log_fn(m)

    import urllib.parse

    # Arama parametreleri - fiyata göre sırala (önce en ucuz)
    params = urllib.parse.urlencode({
        "kelime": query,
        "sira": "fiyat",
        "siraturu": "ASC",
    })
    search_url = f"https://www.nadirkitap.com/kitapara_sonuc.php?{params}"
    log(f"  🔍 Arama URL: {search_url}")

    # Yeni context ile sayfayı aç
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        locale="tr-TR",
        viewport={"width": 1280, "height": 800},
    )
    page = ctx.new_page()

    try:
        # 1. Sayfaya git ve ağ aktivitesinin durmasını bekle
        log("  ⏳ Sayfa yükleniyor (networkidle)...")
        page.goto(search_url, wait_until="networkidle", timeout=30000)

        # 2. Kitap linklerinin ortaya çıkması için biraz daha bekle
        page.wait_for_timeout(3000)  # 3 saniye ekstra bekle

        # 3. Güncel ürün linklerini ve fiyatları DOM'dan topla
        candidates = collect_product_candidates(page)

        if not candidates:
            log("  ⚠️ Ürün linki/fiyatı bulunamadı. Sayfa yapısı değişmiş olabilir.")
            ctx.close()
            return None, None, None

        log(f"  📚 Toplam {len(candidates)} ürün adayı bulundu. Fiyatlar okunuyor...")

        best_price = float("inf")
        best_url = None
        best_title = None

        for candidate in candidates:
            try:
                href = normalize_nadirkitap_url(candidate.get("url"))
                if not is_product_url(href):
                    continue

                prices = parse_price_values(candidate.get("text", ""))
                if not prices:
                    continue

                # İndirimli ürünlerde eski ve yeni fiyat birlikte yazılabiliyor;
                # kullanıcı için ödenecek tutar en düşük görünen TL değeridir.
                price = min(prices)
                title = clean_title(candidate.get("title"), query)

                if price < best_price:
                    best_price = price
                    best_url = href
                    best_title = title
                    log(f"  💰 Yeni en ucuz: {price:.2f} ₺ -> {href[:80]}...")

            except Exception:
                continue
        ctx.close()

        if best_url:
            log(f"  ✅ En ucuz ilan bulundu: {best_price:.2f} ₺")
            return best_url, best_price, best_title
        else:
            log("  ❌ Hiçbir ilanda fiyat okunamadı. Seçiciler güncellenmeli.")
            return None, None, None

    except Exception as e:
        log(f"  ❌ Arama sırasında kritik hata: {str(e)[:100]}")
        ctx.close()
        return None, None, None


# ================= ARAYÜZ (GUI) =================
# ... (Arayüz kodu aşağıda aynen yer alacak, değişmedi) ...

class App(tk.Tk):

    def __init__(self):
        super().__init__()
        self.title("NadirKitap Fiyat Botu (ISBN Metodu)")
        self.geometry("1020x760")
        self.configure(bg=BG_DARK)
        self.resizable(True, True)

        self.txt_path  = tk.StringVar()
        self.delay_var = tk.DoubleVar(value=1.5)
        self.results   = []
        self._stop     = False

        self._ui()

    def _ui(self):
        # --- BAŞLIK ---
        hdr = tk.Frame(self, bg=BG_DARK)
        hdr.pack(fill="x", padx=24, pady=(18, 4))
        tk.Label(hdr, text="📚 NadirKitap", font=("Georgia", 22, "bold"), fg=ACCENT, bg=BG_DARK).pack(side="left")
        tk.Label(hdr, text=" Fiyat Karşılaştırma Botu (En Ucuz ISBN Metodu)", font=("Georgia", 22), fg=TEXT_PRI, bg=BG_DARK).pack(side="left")
        tk.Label(self, text="TXT'deki kitapları arar • ISBN ile en ucuz satıcıyı bulur • Tüm fiyatları karşılaştırır", font=("Helvetica", 10), fg=TEXT_MUT, bg=BG_DARK).pack(anchor="w", padx=26, pady=(0, 12))
        ttk.Separator(self).pack(fill="x", padx=20, pady=2)

        # --- DOSYA ve AYARLAR KARTI ---
        card = tk.Frame(self, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", padx=20, pady=10, ipady=10)

        # Dosya Seçme Satırı
        fr = tk.Frame(card, bg=BG_CARD)
        fr.pack(fill="x", padx=14, pady=6)
        tk.Label(fr, text="📄 TXT Dosyası:", fg=TEXT_PRI, bg=BG_CARD, font=("Helvetica", 11, "bold"), width=14, anchor="w").pack(side="left")
        tk.Label(fr, textvariable=self.txt_path, fg=TEXT_MUT, bg=BG_DARK, font=("Courier", 10), anchor="w", relief="sunken", padx=8, pady=3, width=58).pack(side="left", padx=6)
        tk.Button(fr, text=" Dosya Seç ", command=self._pick, bg=ACCENT, fg="white", font=("Helvetica", 10, "bold"), bd=0, cursor="hand2", padx=8, pady=4, activebackground=ACCENT_DARK, activeforeground="white").pack(side="left")
        tk.Label(card, text="  ℹ  Her satıra bir kitap adı yazın. 'Kitap Adı | Yazar' formatı da kabul edilir.", fg=TEXT_MUT, bg=BG_CARD, font=("Helvetica", 9)).pack(anchor="w", padx=14)

        # Gecikme Ayarı
        dr = tk.Frame(card, bg=BG_CARD)
        dr.pack(fill="x", padx=14, pady=(8, 4))
        tk.Label(dr, text="⏱  İstekler arası bekleme (sn):", fg=TEXT_PRI, bg=BG_CARD, font=("Helvetica", 11)).pack(side="left")
        tk.Scale(dr, from_=0.5, to=6.0, resolution=0.5, orient="horizontal", variable=self.delay_var, bg=BG_CARD, fg=TEXT_PRI, troughcolor=BG_DARK, activebackground=ACCENT, highlightthickness=0, length=220).pack(side="left", padx=8)
        tk.Label(dr, textvariable=self.delay_var, fg=ACCENT, bg=BG_CARD, font=("Helvetica", 11, "bold"), width=4).pack(side="left")

        # Butonlar
        br = tk.Frame(card, bg=BG_CARD)
        br.pack(fill="x", padx=14, pady=(6, 2))
        self.btn_start = self._btn(br, "▶ Başlat",  SUCCESS, "#16a34a", self._start)
        self.btn_stop  = self._btn(br, "⏹ Durdur",  ERROR_COL, "#b91c1c", self._stop_fn, state="disabled")
        self.btn_save  = self._btn(br, "💾 Kaydet", BG_HOVER, BORDER, self._save, state="disabled", fg=TEXT_PRI)
        self.btn_open  = self._btn(br, "🌐 Tümünü Aç", BG_HOVER, BORDER, self._open_all, state="disabled", fg=TEXT_PRI)

        # İlerleme Çubuğu
        pf = tk.Frame(self, bg=BG_DARK)
        pf.pack(fill="x", padx=20, pady=(0, 4))
        self.lbl_prog = tk.Label(pf, text="Hazır.", fg=TEXT_MUT, bg=BG_DARK, font=("Helvetica", 10), anchor="w")
        self.lbl_prog.pack(anchor="w")
        self.progress = ttk.Progressbar(pf, mode="determinate")
        self.progress.pack(fill="x", pady=3)

        # Sonuç Tablosu
        tf = tk.Frame(self, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        tf.pack(fill="both", expand=True, padx=20, pady=(0, 4))
        tk.Label(tf, text="📋 Sonuçlar (linke çift tıkla → aç)", fg=TEXT_PRI, bg=BG_CARD, font=("Helvetica", 11, "bold")).pack(anchor="w", padx=10, pady=5)

        cols = ("Arama Terimi", "Başlık", "En Ucuz Fiyat", "Link")
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", height=9)
        self._style_tree()
        self.tree.heading("Arama Terimi", text="🔎 Arama Terimi")
        self.tree.heading("Başlık", text="📖 Bulunan Başlık")
        self.tree.heading("En Ucuz Fiyat", text="💰 Fiyat")
        self.tree.heading("Link", text="🔗 Link")
        self.tree.column("Arama Terimi", width=200, anchor="w")
        self.tree.column("Başlık", width=230, anchor="w")
        self.tree.column("En Ucuz Fiyat", width=100, anchor="center")
        self.tree.column("Link", width=450, anchor="w")

        vsb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(tf, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=(0, 8))
        vsb.pack(side="right", fill="y", pady=(0, 8))
        hsb.pack(side="bottom", fill="x", padx=8)
        self.tree.bind("<Double-1>", self._open_row)

        # Log Penceresi
        lf = tk.Frame(self, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        lf.pack(fill="x", padx=20, pady=(0, 14))
        tk.Label(lf, text="📡 Günlük", fg=TEXT_PRI, bg=BG_CARD, font=("Helvetica", 11, "bold")).pack(anchor="w", padx=10, pady=4)
        self.log = scrolledtext.ScrolledText(lf, height=7, bg=BG_DARK, fg=TEXT_MUT, font=("Courier", 9), bd=0, relief="flat", state="disabled")
        self.log.pack(fill="x", padx=8, pady=(0, 8))

    def _btn(self, parent, text, bg, abg, cmd, state="normal", fg="white"):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, font=("Helvetica", 10, "bold"), bd=0, cursor="hand2", padx=12, pady=5, state=state, activebackground=abg, activeforeground=fg)
        b.pack(side="left", padx=(0, 8))
        return b

    def _style_tree(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("Treeview", background=BG_DARK, fieldbackground=BG_DARK, foreground=TEXT_PRI, rowheight=28, font=("Helvetica", 10))
        s.configure("Treeview.Heading", background=BG_HOVER, foreground=ACCENT, font=("Helvetica", 10, "bold"), relief="flat")
        s.map("Treeview", background=[("selected", ACCENT_DARK)])

    def _pick(self):
        p = filedialog.askopenfilename(title="TXT Dosyası Seç", filetypes=[("Text", "*.txt"), ("Tüm", "*.*")])
        if p:
            self.txt_path.set(p)
            self._log(f"📂 {p}")

    def _log(self, msg):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _prog(self, cur, total, lbl=""):
        pct = int(cur / total * 100) if total else 0
        self.progress["value"] = pct
        self.lbl_prog.configure(text=lbl or f"{cur}/{total} (%{pct})")
        self.update_idletasks()

    def _add_row(self, query, url, price, title):
        price_str = f"{price:.2f} ₺" if price is not None else "—"
        tag = "ok" if url else "fail"
        iid = self.tree.insert("", "end", values=(query, title or "—", price_str, url or "Bulunamadı"), tags=(tag,))
        self.tree.tag_configure("ok", foreground=TEXT_PRI)
        self.tree.tag_configure("fail", foreground=ERROR_COL)
        self.tree.see(iid)

    def _open_row(self, _event):
        sel = self.tree.selection()
        if sel:
            url = self.tree.item(sel[0])["values"][3]
            if str(url).startswith("http"):
                webbrowser.open(url)

    def _open_all(self):
        for iid in self.tree.get_children():
            url = self.tree.item(iid)["values"][3]
            if str(url).startswith("http"):
                webbrowser.open(url)
                time.sleep(0.2)

    def _start(self):
        path = self.txt_path.get().strip()
        if not path or not os.path.exists(path):
            messagebox.showwarning("Dosya Yok", "Geçerli bir TXT dosyası seçin.")
            return

        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        if not lines:
            messagebox.showinfo("Boş", "Dosyada arama terimi bulunamadı.")
            return

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            messagebox.showerror("Eksik Kütüphane", "Playwright kurulu değil! Lütfen kurulum için terminal'de 'pip install playwright' ve 'playwright install chromium' komutlarını çalıştırın.")
            return

        for row in self.tree.get_children():
            self.tree.delete(row)
        self.results.clear()
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.btn_save.configure(state="disabled")
        self.btn_open.configure(state="disabled")
        self._stop = False

        self._log(f"🚀 Başlatıldı — {len(lines)} kitap aranacak\n")
        threading.Thread(target=self._run, args=(lines,), daemon=True).start()

    def _stop_fn(self):
        self._stop = True
        self._log("⏹ Durdurma isteği…")

    def _run(self, queries):
        pw = None
        browser = None
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            browser = pw.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
            )
        except Exception as e:
            self.after(0, self._log, f"❌ Tarayıcı başlatılamadı: {e}")
            self.after(0, self._finish)
            return

        delay = self.delay_var.get()
        total = len(queries)

        for i, raw in enumerate(queries, 1):
            if self._stop:
                self.after(0, self._log, "🛑 Durduruldu.")
                break

            parts = [p.strip() for p in raw.split("|")]
            query = " ".join(parts)

            self.after(0, self._prog, i, total, f"[{i}/{total}] {raw}")
            self.after(0, self._log, f"\n[{i}/{total}] ── {raw}")

            url, price, title = search_book(
                browser, query,
                log_fn=lambda m: self.after(0, self._log, m),
                delay=delay,
            )

            self.results.append({"sorgu": raw, "url": url, "fiyat": price, "baslik": title})
            self.after(0, self._add_row, raw, url, price, title)
            self.after(0, self._log, f"  ✅ Sonuç: {url or 'bulunamadı'}")

            if i < total and not self._stop:
                time.sleep(delay)

        if browser:
            try: browser.close()
            except: pass
        if pw:
            try: pw.stop()
            except: pass
        self.after(0, self._finish)

    def _finish(self):
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        found = sum(1 for r in self.results if r["url"])
        if found:
            self.btn_save.configure(state="normal")
            self.btn_open.configure(state="normal")
        self.progress["value"] = 100
        self.lbl_prog.configure(text=f"✅ Tamamlandı! {found}/{len(self.results)} kitap için link bulundu.")
        self._log(f"\n🎉 Bitti. {found}/{len(self.results)} sonuç.")

    def _save(self):
        if not self.results:
            return
        p = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text", "*.txt"), ("CSV", "*.csv")], initialfile=f"nadirkitap_{datetime.now():%Y%m%d_%H%M%S}")
        if not p:
            return
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"NadirKitap Fiyat Sonuçları — {datetime.now():%Y-%m-%d %H:%M}\n")
            f.write("=" * 80 + "\n\n")
            for r in self.results:
                price_str = f"{r['fiyat']:.2f} ₺" if r['fiyat'] is not None else "—"
                f.write(f"Sorgu  : {r['sorgu']}\n")
                if r["baslik"] and r["baslik"] != r["sorgu"]:
                    f.write(f"Başlık : {r['baslik']}\n")
                f.write(f"Fiyat  : {price_str}\n")
                f.write(f"Link   : {r['url'] or 'Bulunamadı'}\n")
                f.write("-" * 60 + "\n")
        self._log(f"💾 Kaydedildi: {p}")
        messagebox.showinfo("Kaydedildi", f"Sonuçlar kaydedildi:\n{p}")


if __name__ == "__main__":
    App().mainloop()