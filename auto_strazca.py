# -*- coding: utf-8 -*-
"""
Auto strážca – hľadá autá na flip na autobazar.eu (pokrýva aj autobazar.sk
a autovia.sk – je to jedna databáza) a na auto.bazos.sk.

Použitie:
    python auto_strazca.py          # jeden beh (sken + kúsok obnovy trhu)
    python auto_strazca.py market   # úplné naplnenie databázy trhových cien
    python auto_strazca.py test     # diagnostika – čo vidí, bez upozornení
"""
import json
import os
import random
import re
import sqlite3
import statistics
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

import config as C

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "auto.db")
EU = "https://www.autobazar.eu"
BAZOS = "https://auto.bazos.sk"
EU_PRIVATE = 23348
EU_SELLER_NAMES = {23348: "súkromník", 30726: "firma", 30852: "autorizovaný predajca"}

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")
S = requests.Session()
S.headers.update({
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "sk-SK,sk;q=0.9,cs;q=0.8,en;q=0.6",
})

DEBUG = os.environ.get("DEBUG") == "1"


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def norm(s):
    """malé písmená, bez diakritiky, bez apostrofov"""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"['’`´]", "", s.lower())


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ============================================================================
# Databáza
# ============================================================================
def db():
    con = sqlite3.connect(DB_PATH, timeout=120)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS listings(
        id TEXT PRIMARY KEY, src TEXT, grp TEXT, title TEXT, url TEXT,
        price INTEGER, first_price INTEGER, year INTEGER, km INTEGER, kw INTEGER,
        fuel TEXT, gearbox TEXT, kraj TEXT, place TEXT, user_id TEXT,
        private INTEGER, status TEXT, note TEXT,
        first_seen TEXT, last_seen TEXT, alerted_profit INTEGER, fingerprint TEXT);
    CREATE TABLE IF NOT EXISTS market(
        id TEXT PRIMARY KEY, grp TEXT, year INTEGER, km INTEGER, kw INTEGER,
        fuel TEXT, gearbox TEXT, price INTEGER, dealer INTEGER, last_seen TEXT);
    CREATE INDEX IF NOT EXISTS market_grp ON market(grp, fuel, year);
    CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
    """)
    migrate(con)
    return con


MARKET_EXTRA = {
    "sef": "TEXT", "title": "TEXT", "url": "TEXT", "kraj": "TEXT", "private": "INTEGER",
    "first_seen": "TEXT", "first_price": "INTEGER", "min_price": "INTEGER",
    "price_drops": "INTEGER DEFAULT 0", "first_drop_at": "TEXT", "gone_at": "TEXT",
    "preexisting": "INTEGER DEFAULT 1", "ratio": "REAL",
}
LISTINGS_EXTRA = {"gone_at": "TEXT", "last_check": "TEXT"}


def migrate(con):
    """Doplní stĺpce pre štatistiky do starších databáz (nič nemaže)."""
    for table, cols in (("market", MARKET_EXTRA), ("listings", LISTINGS_EXTRA)):
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for c, t in cols.items():
            if c not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {c} {t}")
    con.execute("CREATE INDEX IF NOT EXISTS market_sef ON market(sef, gone_at)")
    con.execute("UPDATE market SET private = 1 - dealer WHERE private IS NULL")
    if kv_get(con, "reset_v2") is None:
        # staršia verzia ukladala 'podobné inzeráty' iných modelov – dáta trhu začneme odznova
        con.execute("DELETE FROM market")
        con.execute("DELETE FROM listings WHERE src='eu'")
        con.execute("DELETE FROM kv WHERE key LIKE 'sweep_done_%' OR key IN ('market_cursor', 'stats_start')")
        kv_set(con, "reset_v2", now_iso())
    if kv_get(con, "stats_start") is None:
        kv_set(con, "stats_start", now_iso())
    con.commit()


def kv_get(con, k, default=None):
    r = con.execute("SELECT value FROM kv WHERE key=?", (k,)).fetchone()
    return r[0] if r else default


def kv_set(con, k, v):
    con.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, str(v)))


# ============================================================================
# Telegram
# ============================================================================
def tg(text, preview=True):
    if not C.TELEGRAM_TOKEN or not C.TELEGRAM_CHAT_ID:
        log("[TG chýba token]", text[:200].replace("\n", " | "))
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{C.TELEGRAM_TOKEN}/sendMessage",
            data={"chat_id": C.TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": "false" if preview else "true"},
            timeout=20)
        if r.status_code != 200:
            log("Telegram chyba", r.status_code, r.text[:200])
    except Exception as e:
        log("Telegram výnimka", e)


SITE_NAMES = {"eu": "autobazar.eu", "bazos": "Bazoš"}


def notify_all(text):
    """Dôležité varovania idú do oboch botov (strážca aj štatistiky)."""
    tg(text, preview=False)
    try:
        import stats as stats_mod
        if C.STATS_TOKEN:
            stats_mod.tg_send(text)
    except Exception as e:
        log("štatistiky – varovanie neodoslané:", e)


def site_paused(con, site):
    until = kv_get(con, f"pause_{site}")
    return bool(until) and datetime.fromisoformat(until) > datetime.now(timezone.utc)


def site_fail(con, site, reason):
    """Poistka: stránka blokuje alebo nevracia dáta → správa hneď, potom každých 6 h,
    a 1 hodinu ju necháme na pokoji, aby sa blok neprehlboval."""
    t = datetime.now(timezone.utc)
    since = kv_get(con, f"down_since_{site}")
    if not since:
        kv_set(con, f"down_since_{site}", t.isoformat())
        since = t.isoformat()
    kv_set(con, f"pause_{site}", (t + timedelta(minutes=C.BLOCK_PAUSE_MIN)).isoformat())
    last = kv_get(con, f"down_warn_{site}")
    if not last or datetime.fromisoformat(last) < t - timedelta(hours=6):
        kv_set(con, f"down_warn_{site}", t.isoformat())
        hours = (t - datetime.fromisoformat(since)).total_seconds() / 3600
        notify_all(f"🚨 <b>Auto strážca – {SITE_NAMES[site]} nefunguje</b>\n"
                   f"Dôvod: {esc(reason)}\n"
                   f"Problém trvá {hours:.0f} h. Bot teraz {C.BLOCK_PAUSE_MIN} min počká a skúsi to znova. "
                   f"Keď sa to obnoví, dám vedieť.")
    con.commit()


def site_ok(con, site):
    since = kv_get(con, f"down_since_{site}")
    if since:
        hours = (datetime.now(timezone.utc) - datetime.fromisoformat(since)).total_seconds() / 3600
        notify_all(f"✅ <b>{SITE_NAMES[site]} opäť funguje</b> (výpadok {hours:.1f} h).")
        con.execute("DELETE FROM kv WHERE key IN (?, ?, ?)",
                    (f"down_since_{site}", f"down_warn_{site}", f"pause_{site}"))
        con.commit()


def warn_once(con, key, text, hours=6):
    last = kv_get(con, "warn_" + key)
    if last and datetime.fromisoformat(last) > datetime.now(timezone.utc) - timedelta(hours=hours):
        return
    kv_set(con, "warn_" + key, now_iso())
    con.commit()
    tg("⚠️ <b>Auto strážca</b>\n" + text, preview=False)


# ============================================================================
# Sieť
# ============================================================================
class Blocked(Exception):
    pass


def get(url, delay):
    time.sleep(random.uniform(*delay))
    for attempt in range(2):
        try:
            r = S.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"} if "bazos.sk" in url else None)
            if r.status_code == 200:
                return r.text
            if r.status_code in (403, 429):
                raise Blocked(f"{r.status_code} {url}")
            log("HTTP", r.status_code, url)
            return None
        except requests.RequestException as e:
            log("sieť", e)
            time.sleep(5)
    return None


# ============================================================================
# Rozpoznávanie údajov z textu
# ============================================================================
EXCLUDE_TEXT = [
    r"(?<!ne)(?<!nie )havar", r"\bburan", r"\bbouran", r"totalk", r"po nehode", r"po havarii",
    r"na diely", r"na nahradne diely", r"nepojazdn", r"nepojazdne",
    r"bez stk", r"stk (je )?(prepadnut|neplatn|skoncil)", r"neplatn\w* stk",
    r"\bklepe", r"\bzerie olej", r"\bberie olej", r"\bide do oleja", r"\bpali olej",
    r"zadret", r"zadren", r"tesneni\w* hlavy", r"prasknut\w* hlav",
    r"(vadn|pokazen|zl[aá]|nefunkcn)\w* prevodovk", r"prevodovka (je )?(vadn|pokazen|zl|nefunkcn)",
    r"nesradi|zle radi|pada zo? rychlost", r"chyba prevodovk",
    r"vyraden\w* z evidencie", r"odhlasen\w* z evidencie", r"bez tp\b|bez papierov",
    r"\bnepreclen", r"\bna nahradne\b", r"motor (je )?(na opravu|vadn|pokazen)",
    r"porucha motora", r"svieti (motor|check|kontrolka motora)", r"check engine",
    r"\bnejazdi\b|\bnenaskoci\b|\bnestartuje\b",
]
EXCLUDE_RE = re.compile("|".join(EXCLUDE_TEXT))

DEALER_TEXT = [
    r"odpocet dph", r"cena (je )?(s|bez) dph", r"moznost (financovania|leasingu|uveru)",
    r"na splatky", r"\bleasing", r"(?<!nie som )(?<!nie )(?<!ziadny )autobazar", r"autosalon", r"kde nas najdete",
    r"splnomocnenie", r"\bs\.? ?r\.? ?o\b", r"\ba\.s\.", r"garancia (km|najazdu)",
    r"v ponuke mame", r"vykup (aut|vozidiel)", r"protiucet", r"komisn\w* predaj",
    r"zaruka (na|\d)", r"\bdovoz na objednavku\b", r"\bnasa ponuka\b", r"\bkontaktujte nas\b",
    r"\bnase (vozidla|auta)\b", r"\bprihlasenie (v cene|zabezpecime)\b",
]
DEALER_RE = re.compile("|".join(DEALER_TEXT))
DEALER_NAME_RE = re.compile(r"s\.? ?r\.? ?o\b|\ba\.? ?s\.|\bauto|\bcars?\b|motors?\b|bazar|trade|leasing|predaj")

NOT_REGISTERED_RE = re.compile(r"neprihlasen|bez (sk )?ec\b|bez spz|bez evc|nemecke (tp|papiere)|"
                               r"dovezen\w* (z|zo) \w+.{0,30}(neprihl|bez ec)")

FAULT_TRIGGER = re.compile(
    r"\b(treba|potrebuj|potrebn|nutn|ziada si|bude treba|na vymenu|vymenit|opravit|"
    r"dosluhuj|prekluzuj|pisti|piska|huc[ia]|nefunguj|nejde|vadn|pokazen|odchadza|"
    r"zle|chyba|porucha|unik|tecie)")
FIXED_RE = re.compile(r"(nov[aáeyoú]\w*|vymenen\w*|menen\w*|po vymene|po servise|opraven\w*|"
                      r"robene|robena|robeny|robil|servis)\W+(\w+\W+){0,2}$")


MINOR_RE = re.compile(r"radi|bluetooth|osvetlen|ziarov|ostrekov|stierac|zamok|central|okno|okien|"
                      r"zrkadl|senzor|parkovac|kamera|navigac|displej|reproduktor|vyhrievan|zapalovac|"
                      r"usb|odkladac|madlo|kluka|rolet|strecne okno|tempomat")


def detect_faults(t):
    """Vráti (zoznam (názov, cena), neznáma_porucha: bool). t je normalizovaný text."""
    found = {}
    unknown = False
    sentences = re.split(r"[.!?\n;]|,\s(?=[a-z])", t)
    for s in sentences:
        if not FAULT_TRIGGER.search(s):
            continue
        hit = False
        for pat, (name, cost) in C.REPAIRS:
            m = re.search(pat, s)
            if not m:
                continue
            # "nová spojka", "vymenené rozvody" = už opravené, nie porucha
            before = s[max(0, m.start() - 30):m.start()]
            if FIXED_RE.search(before) and not re.search(r"(treba|potrebuj|nutn|na vymenu)", s):
                hit = True
                continue
            found[name] = cost
            hit = True
        if not hit and MINOR_RE.search(s):
            continue
        if not hit and re.search(r"\b(porucha|chyba|nefunguje|nejde|vadn|pokazen)", s):
            if not re.search(r"(bez (poruch|chyb|problem)|ziadn\w* (poruch|chyb|problem)|"
                             r"nema (poruch|chyb)|vsetko (funguje|ide))", s):
                unknown = True
    return list(found.items()), unknown


YEAR_RE = re.compile(
    r"(?:r\.?\s?v\.?|rok\w*(?:\s+vyroby)?|vyroba|vyroben\w*|prva evidencia|1\.\s?evidencia|"
    r"\brv\b|modelovy rok)\s*[:.\-–]?\s*(?:\d{1,2}\s?[./]\s?)?((?:19|20)\d{2})")
YEAR_ANY = re.compile(r"(?<![\d.,/])((?:199|200|201|202)\d)(?![\d.,])")
KM_RE = re.compile(r"(\d{1,3}(?:[ .\u00a0’',]\d{3})+|\d{4,6})\s*(?:km\b|kilomet)")
KM_TIS_RE = re.compile(r"(\d{2,3})\s*(?:tis\.?|tisic\w*|xxx|k)\s*(?:km|kilomet)")
KM_NAJ_RE = re.compile(r"(?:najazden\w*|najeto|nalietan\w*|stav km|tachometer|km)\s*[:\-–]?\s*"
                       r"(\d{1,3}(?:[ .\u00a0’',]\d{3})+|\d{4,6})")
KW_RE = re.compile(r"(\d{2,3})\s*kw")

DIESEL_RE = re.compile(r"(?<![a-z])(tdi|sdi|crdi|cdti|dci|hdi|tdci|d-?4d|i-?dtec|i-?ctdi|cdi|nafta|naftov\w*|"
                       r"diesel|jtd|skyactiv-?d|\d\.\dd|crd|tdid)\b")
PETROL_RE = re.compile(r"(?<![a-z])(tsi|tfsi|mpi|fsi|benzin\w*|vvt-?i|gdi|t-?gdi|i-?vtec|vtec|skyactiv-?g|"
                       r"htp|16v|12v|lpg|cng|turbo benzin|ecoboost|mpi|dual vvt)\b")
AUTO_RE = re.compile(r"\b(dsg|a/t|tiptronic|cvt|e-?cvt|multitronic|powershift|dualogic|steptronic|"
                     r"at[5-9]|automat)\b|automaticka prevodovk|prevodovk\w* (je )?automat|st\.? ?automat")
MANUAL_RE = re.compile(r"\b(manual\w*|m[56]\b|[56]\s?-?st\w*\.? ?manual|\d-?stup\w* manual)")


def parse_int(s):
    return int(re.sub(r"\D", "", s)) if s and re.search(r"\d", s) else None


def parse_year(title, text):
    for src in (text, title):
        m = YEAR_RE.search(src)
        if m:
            y = int(m.group(1))
            if 1990 <= y <= datetime.now().year + 1:
                return y
    m = YEAR_ANY.search(title)
    if m:
        return int(m.group(1))
    return None


def parse_km(text):
    cands = []
    for m in KM_NAJ_RE.finditer(text):
        cands.append(parse_int(m.group(1)))
    for m in KM_RE.finditer(text):
        cands.append(parse_int(m.group(1)))
    for m in KM_TIS_RE.finditer(text):
        cands.append(int(m.group(1)) * 1000)
    cands = [c for c in cands if c and 3000 <= c <= 700_000]
    return cands[0] if cands else None


def parse_fuel(t):
    if re.search(r"\bhybrid", t):
        return "hybrid"
    explicit_d = re.search(r"\b(diesel|nafta|naftov)", t)
    explicit_b = re.search(r"\bbenzin", t)
    if explicit_d and not explicit_b:
        return "diesel"
    if explicit_b and not explicit_d:
        return "lpg" if re.search(r"\blpg\b", t) else "benzin"
    d, b = DIESEL_RE.search(t), PETROL_RE.search(t)
    if d and not b:
        return "diesel"
    if b and not d:
        return "lpg" if re.search(r"\blpg\b", t) else "benzin"
    if d and b:
        return "diesel" if d.start() < b.start() else "benzin"
    return None


def parse_gearbox(t):
    if AUTO_RE.search(t):
        return "auto"
    if MANUAL_RE.search(t):
        return "manual"
    return "manual"   # na Slovensku pri lacných autách prevláda manuál


def fuel_from_eu(v):
    v = norm(v)
    if "hybrid" in v:
        return "hybrid"
    if "lpg" in v or "cng" in v:
        return "lpg"
    if "benzin" in v:
        return "benzin"
    if "diesel" in v:
        return "diesel"
    return None


def gearbox_from_eu(v):
    v = norm(v)
    if "automat" in v:
        return "auto"
    return "manual"


# ============================================================================
# Lokalita
# ============================================================================
def psc_to_kraj(psc):
    """Bazoš PSČ → (kraj, okres_poprad?). None = mimo povolenej oblasti."""
    p = re.sub(r"\D", "", psc or "")
    if len(p) < 3:
        return None
    p3 = int(p[:3])
    if 800 <= p3 <= 903:
        return "Bratislavský kraj"
    if p3 in (905, 908, 909) or 917 <= p3 <= 926 or 929 <= p3 <= 932:
        return "Trnavský kraj"
    if 904 <= p3 <= 916 or p3 in (957, 958) or 971 <= p3 <= 972:
        return "Trenčiansky kraj"
    if 927 <= p3 <= 928 or 934 <= p3 <= 956:
        return "Nitriansky kraj"
    if 960 <= p3 <= 999:
        return "Banskobystrický kraj"
    if 17 <= p3 <= 20:
        return "Trenčiansky kraj"
    if 10 <= p3 <= 39:
        return "Žilinský kraj"
    if p3 in (58, 59):
        return "Prešovský kraj"
    return None


def eu_location(loc):
    names = (loc or {}).get("parentNames") or []
    name = (loc or {}).get("name") or ""
    kraj = next((n for n in names if n.endswith("kraj")), name if name.endswith("kraj") else None)
    okres = next((n for n in names if n.startswith("okres")), None)
    if "Slovensko" not in names and kraj is None:
        return None, name
    return (kraj, okres), name


def area_ok(kraj, okres=None):
    if kraj not in C.ALLOWED_KRAJE:
        return False
    if kraj == "Prešovský kraj":
        return okres in C.PRESOV_ALLOWED_OKRESY
    return True


# ============================================================================
# Trhová cena
# ============================================================================
VARIANT_RE = re.compile(C.EXCLUDE_VARIANTS)


def market_value(con, grp, year, km, fuel, gearbox, kw, exclude_id=None):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=C.MARKET_MAX_AGE_DAYS)).isoformat()
    fuels = ("benzin", "lpg") if fuel in ("benzin", "lpg") else (fuel,)
    rows = con.execute(
        f"SELECT * FROM market WHERE grp=? AND fuel IN ({','.join('?'*len(fuels))}) "
        f"AND year BETWEEN ? AND ? AND last_seen>=? AND id!=?",
        (grp, *fuels, year - 2, year + 2, cutoff, exclude_id or "")).fetchall()
    for dy, dkm in ((1, 0.20), (1, 0.35), (2, 0.35), (2, 0.5)):
        win = max(25_000, km * dkm)
        c = [r for r in rows if abs(r["year"] - year) <= dy and r["km"] and abs(r["km"] - km) <= win]
        same_gb = [r for r in c if r["gearbox"] == gearbox]
        if len(same_gb) >= C.MIN_COMPS or gearbox == "auto":
            c = same_gb
        if kw:
            same_kw = [r for r in c if r["kw"] and abs(r["kw"] - kw) <= kw * 0.15]
            if len(same_kw) >= C.MIN_COMPS:
                c = same_kw
        if len(c) < C.MIN_COMPS:
            continue
        prices = [r["price"] * (C.DEALER_PRICE_FACTOR if r["dealer"] else 1.0) for r in c]
        med = statistics.median(prices)
        prices = [p for p in prices if 0.5 * med <= p <= 2.0 * med]
        if len(prices) < C.MIN_COMPS:
            continue
        return int(statistics.median(prices)), len(prices)
    return None, 0


def save_market(con, car, sef=None):
    """Uloží / aktualizuje auto z autobazar.eu a sleduje jeho život (zlacnenia, zmiznutie)."""
    if not (car["grp"] and car["year"] and car["km"] and car["fuel"] and car["price"]):
        return
    now = now_iso()
    dealer = int(not car["private"])
    row = con.execute("SELECT price, min_price, gone_at, sef FROM market WHERE id=?",
                      (car["id"],)).fetchone()
    if row is None:
        pre = 0 if (sef and kv_get(con, "sweep_done_" + sef)) else 1
        ratio = None
        if not pre:
            med, _ = market_value(con, car["grp"], car["year"], car["km"], car["fuel"],
                                  car["gearbox"], car.get("kw"), exclude_id=car["id"])
            ratio = round(car["price"] / med, 3) if med else None
        con.execute(
            "INSERT INTO market(id, grp, year, km, kw, fuel, gearbox, price, dealer, last_seen, "
            "sef, title, url, kraj, private, first_seen, first_price, min_price, price_drops, "
            "preexisting, ratio) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)",
            (car["id"], car["grp"], car["year"], car["km"], car.get("kw"), car["fuel"],
             car["gearbox"], car["price"], dealer, now, sef, car["title"][:120], car["url"],
             car["kraj"], int(car["private"]), now, car["price"], car["price"], pre, ratio))
        return
    price = car["price"]
    drop = row["price"] is not None and price < row["price"]
    con.execute(
        "UPDATE market SET price=?, dealer=?, last_seen=?, gone_at=NULL, kraj=?, private=?, "
        "title=?, url=?, sef=COALESCE(sef, ?), min_price=MIN(COALESCE(min_price, ?), ?), "
        "price_drops=COALESCE(price_drops,0)+?, "
        "first_drop_at=CASE WHEN ? AND first_drop_at IS NULL THEN ? ELSE first_drop_at END "
        "WHERE id=?",
        (price, dealer, now, car["kraj"], int(car["private"]), car["title"][:120], car["url"],
         sef, price, price, int(drop), int(drop), now, car["id"]))


# ============================================================================
# Hodnotenie inzerátu
# ============================================================================
def evaluate(con, car):
    """car: dict(id, src, grp, title, text, price, year, km, kw, fuel, gearbox, kraj, okres, ...)
    Vráti (ok, dôvod/None, výsledok dict)."""
    t = norm(car["title"] + " \n " + car.get("text", ""))
    if VARIANT_RE.search(norm(car["title"])):
        return False, "variant (RS/Scout/GTI…)", None
    if not (C.BUY_MIN <= car["price"] <= C.BUY_MAX):
        return False, "cena mimo rozpočtu", None
    if not area_ok(car["kraj"], car.get("okres")):
        return False, f"mimo oblasti ({car['kraj']})", None
    if not car["year"] or car["year"] < C.YEAR_MIN:
        return False, f"rok {car['year']}", None
    if not car["fuel"] or car["fuel"] not in C.KM_MAX:
        return False, f"palivo {car['fuel']}", None
    if not car["km"] or car["km"] > C.KM_MAX[car["fuel"]]:
        return False, f"km {car['km']}", None
    if C.ONLY_PRIVATE and not car["private"]:
        return False, "predajca firma", None
    m = EXCLUDE_RE.search(t)
    if m:
        return False, f"vylúčené slovo: {m.group(0)}", None
    faults, unknown = detect_faults(t)
    if unknown:
        return False, "neznáma porucha", None
    if len(faults) > 2:
        return False, "veľa porúch", None

    med, n = market_value(con, car["grp"], car["year"], car["km"], car["fuel"],
                          car["gearbox"], car.get("kw"), exclude_id=car["id"])
    if not med:
        return False, "málo dát o trhu", None

    repair = sum(c for _, c in faults)
    extra = C.NOT_REGISTERED_EXTRA if NOT_REGISTERED_RE.search(t) else 0
    travel = C.TRAVEL.get(car["kraj"], 100)
    sale = med * C.ASK_TO_SALE
    costs = C.RESERVE + C.CLEANING + C.PREPIS + travel + repair + extra
    profit = int(sale - car["price"] - costs)
    need = max(C.MIN_PROFIT, int(C.MIN_PROFIT_PCT * car["price"]))
    res = dict(median=med, comps=n, sale=int(sale), profit=profit, need=need,
               faults=faults, repair=repair, extra=extra, travel=travel,
               suspicious=car["price"] < C.SUSPICIOUS_RATIO * med)
    if profit < need:
        return False, f"zisk {profit} < {need}", res
    return True, None, res


def fmt_eur(x):
    return f"{int(x):,} €".replace(",", " ")


def alert_text(car, res, dropped_from=None):
    src = "Autobazar.eu" if car["src"] == "eu" else "Bazoš"
    gb = "automat" if car["gearbox"] == "auto" else "manuál"
    fuel = {"benzin": "benzín", "diesel": "diesel", "lpg": "benzín + LPG", "hybrid": "hybrid"}[car["fuel"]]
    lines = []
    head = "🔻 <b>ZLACNENÉ</b> " if dropped_from else "🚗 "
    lines.append(f"{head}<b>{esc(car['title'][:90])}</b>")
    price_line = f"💶 <b>{fmt_eur(car['price'])}</b>"
    if dropped_from:
        price_line += f" (predtým {fmt_eur(dropped_from)})"
    price_line += f" → trh ~{fmt_eur(res['median'])} (medián {res['comps']} inz.)"
    lines.append(price_line)
    lines.append(f"📈 Odhad zisku: <b>{fmt_eur(res['profit'])}</b> "
                 f"(predaj ~{fmt_eur(res['sale'])}, po rezerve, prepise, čistení a ceste)")
    spec = f"📅 {car['year']} · 🛣 {car['km']:,} km · ⛽ {fuel} · ⚙️ {gb}".replace(",", " ")
    if car.get("kw"):
        spec += f" · {car['kw']} kW"
    lines.append(spec)
    lines.append(f"📍 {esc(car.get('place') or '')} ({car['kraj']}) · 👤 súkromník · {src}")
    if res["faults"]:
        f = ", ".join(f"{n} ~{c} €" for n, c in res["faults"])
        lines.append(f"🔧 S poruchou: {f} (započítané)")
    if res["extra"]:
        lines.append("📄 Pravdepodobne neprihlásené / dovezené (+150 € započítané)")
    if res["suspicious"]:
        lines.append("⚠️ Podozrivo lacné – over si, či to nie je podvod, splátka alebo vada")
    lines.append(car["url"])
    return "\n".join(lines)


def esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def handle_candidate(con, car, alerts, stats):
    """Uloží inzerát, vyhodnotí ho a prípadne pridá upozornenie."""
    row = con.execute("SELECT * FROM listings WHERE id=?", (car["id"],)).fetchone()
    dropped_from = None
    if row:
        if row["price"] == car["price"]:
            con.execute("UPDATE listings SET last_seen=? WHERE id=?", (now_iso(), car["id"]))
            return
        if car["price"] < row["price"]:
            dropped_from = row["price"]
    ok, why, res = evaluate(con, car)
    fp = f"{car['grp']}|{car['year']}|{round((car['km'] or 0) / 2000)}"
    status = "deal" if ok else "skip"
    if row:
        con.execute("UPDATE listings SET price=?, last_seen=?, status=?, note=? WHERE id=?",
                    (car["price"], now_iso(), status, why, car["id"]))
    else:
        con.execute("INSERT INTO listings(id, src, grp, title, url, price, first_price, year, km, kw, "
                    "fuel, gearbox, kraj, place, user_id, private, status, note, first_seen, last_seen, "
                    "alerted_profit, fingerprint) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (car["id"], car["src"], car["grp"], car["title"], car["url"], car["price"],
                     car["price"], car["year"], car["km"], car.get("kw"), car["fuel"],
                     car["gearbox"], car["kraj"], car.get("place"), car.get("user_id"),
                     int(car["private"]), status, why, now_iso(), now_iso(), None, fp))
    stats[why or "VÝHODNÉ"] = stats.get(why or "VÝHODNÉ", 0) + 1
    if DEBUG:
        log(f"  {car['src']} {car['price']:>6} {car['year']} {car['km']} {car['title'][:45]!r} → "
            f"{why or 'VÝHODNÉ'} {('zisk ' + str(res['profit'])) if res else ''}")
    if not ok:
        return
    prev = row["alerted_profit"] if row else None
    if prev is not None and res["profit"] < prev + 150:
        return
    # rovnaké auto už nahlásené z inej stránky?
    dup = con.execute(
        "SELECT id FROM listings WHERE fingerprint=? AND id!=? AND alerted_profit IS NOT NULL "
        "AND abs(price-?) <= ? * 0.1 AND last_seen>=?",
        (fp, car["id"], car["price"], car["price"],
         (datetime.now(timezone.utc) - timedelta(days=14)).isoformat())).fetchone()
    if dup and not dropped_from:
        return
    con.execute("UPDATE listings SET alerted_profit=? WHERE id=?", (res["profit"], car["id"]))
    alerts.append((res["profit"], alert_text(car, res, dropped_from)))


# ============================================================================
# autobazar.eu
# ============================================================================
def eu_page(url):
    html = get(url, C.EU_DELAY)
    if html is None:
        return None
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise Blocked("autobazar.eu nevrátil dáta (ochrana proti botom?)")
    p = json.loads(m.group(1))["props"]["pageProps"]
    return p


def slug(v):
    return re.sub(r"\s+", "-", norm(v or "").strip())


def eu_records(p, model=None):
    """Vráti (autá daného modelu, počet záznamov na stránke).
    Keď autobazar.eu nič nenájde, doplní 'podobné inzeráty' iných modelov – tie zahodíme."""
    sr = (p or {}).get("searchRecords") or {}
    data = sr.get("data") or []
    if sr.get("foundedSimilarAdv") or sr.get("total") == 0:
        return [], 0
    if model:
        data = [r for r in data if slug(r.get("carModelValue")) == model] if any(
            "carModelValue" in r for r in data) else data
    return data, len(sr.get("data") or [])


def eu_car(rec, grp):
    loc, place = eu_location(rec.get("location"))
    kraj, okres = loc if loc else (None, None)
    user = rec.get("user") or {}
    subj = rec.get("userSubjectType")
    name = norm(user.get("displayName") or "")
    private = subj == EU_PRIVATE and not DEALER_NAME_RE.search(name)
    year = parse_int(str(rec.get("yearValue") or ""))
    return dict(
        id="eu:" + rec["id"], src="eu", grp=grp, title=rec.get("title") or "",
        text="", price=int(rec.get("price") or 0), year=year, km=rec.get("mileage"),
        kw=rec.get("enginePower"), fuel=fuel_from_eu(rec.get("fuelValue") or ""),
        gearbox=gearbox_from_eu(rec.get("gearboxValue") or ""), kraj=kraj, okres=okres,
        place=place, user_id="eu:" + str(user.get("id") or ""), private=private,
        subj=subj, url=f"{EU}/detail/{rec.get('sefName') or 'x'}/{rec['id']}/",
    )


def eu_detail_text(rec_id):
    html = get(f"{EU}/detail/x/{rec_id}/", C.EU_DELAY)
    if not html:
        return ""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return ""
    a = json.loads(m.group(1))["props"]["pageProps"].get("advertisement") or {}
    return (a.get("description") or "") + " " + (a.get("otherEquipment") or "")


def eu_url(brand, model, market=False, page=1):
    q = (f"priceFrom=500&priceTo={C.MARKET_PRICE_MAX}&yearFrom={C.YEAR_MIN - 2}" if market
         else f"priceFrom={C.BUY_MIN}&priceTo={C.BUY_MAX}&yearFrom={C.YEAR_MIN}")
    q += "&sortBy=sortPublish&location=100000000"
    if page > 1:
        q += f"&page={page}"
    return f"{EU}/vysledky/osobne-vozidla/{brand}/{model}/?{q}"


def eu_store_market(con, car, sef=None):
    if car["kraj"] is None or VARIANT_RE.search(norm(car["title"])):
        return
    if EXCLUDE_RE.search(norm(car["title"])):
        return
    save_market(con, car, sef)


def user_ad_count(con, user_id):
    if not user_id or user_id.endswith(":"):
        return 0
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    return con.execute("SELECT count(*) FROM listings WHERE user_id=? AND last_seen>=?",
                       (user_id, since)).fetchone()[0]


def eu_scan(con, alerts, stats, detail_budget, guard):
    sellers = {}
    for grp, cfg in C.MODELS.items():
        for brand, model in cfg["eu"]:
            p = eu_page(eu_url(brand, model))
            recs, raw = eu_records(p, model)
            guard["eu_raw"] += raw
            for rec in recs:
                car = eu_car(rec, grp)
                sellers[car["subj"]] = sellers.get(car["subj"], 0) + 1
                eu_store_market(con, car, f"{brand}/{model}")
                # rýchle predbežné hodnotenie bez detailu
                row = con.execute("SELECT price, status FROM listings WHERE id=?", (car["id"],)).fetchone()
                if row and row["price"] == car["price"]:
                    con.execute("UPDATE listings SET last_seen=? WHERE id=?", (now_iso(), car["id"]))
                    continue
                if car["private"] and user_ad_count(con, car["user_id"]) >= 3:
                    car["private"] = False
                ok, why, res = evaluate(con, car)
                if ok:
                    if detail_budget[0] <= 0:
                        continue          # detail nestihneme – skúsime pri ďalšom behu
                    detail_budget[0] -= 1
                    car["text"] = eu_detail_text(rec["id"])
                    if DEALER_RE.search(norm(car["text"])):
                        car["private"] = False
                handle_candidate(con, car, alerts, stats)
            con.commit()
    return sellers


def market_refresh(con, sefs_limit=None):
    all_sefs = [(grp, b, m) for grp, cfg in C.MODELS.items() for b, m in cfg["eu"]]
    cursor = int(kv_get(con, "market_cursor", 0)) % len(all_sefs)
    n = len(all_sefs) if sefs_limit is None else sefs_limit
    todo = [all_sefs[(cursor + i) % len(all_sefs)] for i in range(min(n, len(all_sefs)))]
    total = 0
    for grp, b, m in todo:
        sef = f"{b}/{m}"
        sweep_start = now_iso()
        complete = False
        for page in range(1, C.MARKET_PAGES + 1):
            p = eu_page(eu_url(b, m, market=True, page=page))
            if p is None:
                break
            recs, raw = eu_records(p, m)
            for rec in recs:
                eu_store_market(con, eu_car(rec, grp), sef)
            total += len(recs)
            con.commit()
            max_page = (p or {}).get("maxPage") or 1
            if raw < 20 or page >= max_page:
                complete = True
                break
        if complete:
            # čo sme pri úplnom prechode nevideli, zmizlo (predané / zmazané)
            gone = con.execute(
                "UPDATE market SET gone_at=? WHERE sef=? AND gone_at IS NULL AND last_seen < ?",
                (sweep_start, sef, sweep_start)).rowcount
            con.execute("UPDATE listings SET gone_at=? WHERE id IN (SELECT id FROM market "
                        "WHERE sef=? AND gone_at=?) AND gone_at IS NULL", (sweep_start, sef, sweep_start))
            kv_set(con, "sweep_done_" + sef, sweep_start)
            con.commit()
            log(f"trh: {grp} / {m} hotovo, zmizlo {gone}")
        else:
            log(f"trh: {grp} / {m} neúplné (limit strán) – zmiznuté nepočítam")
    kv_set(con, "market_cursor", (cursor + len(todo)) % len(all_sefs))
    con.commit()
    return total


# ============================================================================
# auto.bazos.sk
# ============================================================================
BAZOS_GROUPS = {}
for _grp, _cfg in C.MODELS.items():
    _cat, _inc, _exc = _cfg["bazos"]
    BAZOS_GROUPS.setdefault(_cat, []).append(
        (_grp, re.compile(_inc), re.compile(_exc) if _exc else None))


def bazos_group(cat, title):
    t = norm(title)
    for grp, inc, exc in BAZOS_GROUPS.get(cat, []):
        if inc.search(t) and not (exc and exc.search(t)):
            return grp
    return None


def bazos_list(cat, offset):
    path = f"/{cat}/" if offset == 0 else f"/{cat}/{offset}/"
    url = (f"{BAZOS}{path}?hledat=&rubriky=auto&hlokalita={C.BAZOS_PSC}&humkreis={C.BAZOS_RADIUS}"
           f"&cenaod={C.BUY_MIN}&cenado={C.BUY_MAX}&order=&kitx=ano")
    html = get(url, C.BAZOS_DELAY)
    if html is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for ad in soup.select("div.inzeraty"):
        a = ad.select_one("h2.nadpis a")
        if not a:
            continue
        m = re.search(r"/inzerat/(\d+)/", a.get("href", ""))
        if not m:
            continue
        price = parse_int((ad.select_one(".inzeratycena") or a).get_text(" "))
        lok = ad.select_one(".inzeratylok")
        lok_txt = lok.get_text("\n").strip() if lok else ""
        psc = re.search(r"\d{3}\s?\d{2}", lok_txt)
        user = None
        for sp in ad.select("span[onclick]"):
            mm = re.search(r"'rating','\d+','(\d+)'", sp.get("onclick", ""))
            if mm:
                user = mm.group(1)
        popis = ad.select_one(".popis")
        out.append(dict(
            bid=m.group(1), title=a.get_text(" ", strip=True),
            url=BAZOS + a["href"] if a["href"].startswith("/") else a["href"],
            price=price, place=lok_txt.split("\n")[0], psc=psc.group(0) if psc else "",
            text=popis.get_text(" ", strip=True) if popis else "", user=user,
        ))
    return out


def bazos_detail_text(url):
    html = get(url, C.BAZOS_DELAY)
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    d = soup.select_one(".popisdetail")
    return d.get_text(" ", strip=True) if d else ""


def bazos_scan(con, alerts, stats, detail_budget, guard):
    seen_users = {}
    items = []
    for cat in BAZOS_GROUPS:
        for page in range(C.BAZOS_PAGES):
            ads = bazos_list(cat, page * 40)
            guard["bazos_raw"] += len(ads)
            for ad in ads:
                ad["cat"] = cat
                items.append(ad)
                if ad["user"]:
                    seen_users[ad["user"]] = seen_users.get(ad["user"], 0) + 1
            if len(ads) < 40:
                break
    for ad in items:
        grp = bazos_group(ad["cat"], ad["title"])
        if not grp or not ad["price"]:
            continue
        cid = "bazos:" + ad["bid"]
        row = con.execute("SELECT price, status FROM listings WHERE id=?", (cid,)).fetchone()
        if row and row["price"] == ad["price"]:
            con.execute("UPDATE listings SET last_seen=? WHERE id=?", (now_iso(), cid))
            continue
        kraj = psc_to_kraj(ad["psc"])
        okres = "okres Poprad" if kraj == "Prešovský kraj" else None
        user_ads = seen_users.get(ad["user"], 0)
        if ad["user"]:
            user_ads = max(user_ads, user_ad_count(con, "bazos:" + ad["user"]))
        text = ad["text"]
        t = norm(ad["title"] + " " + text)
        car = dict(
            id=cid, src="bazos", grp=grp, title=ad["title"], text=text, price=ad["price"],
            year=parse_year(norm(ad["title"]), t), km=parse_km(t), kw=None,
            fuel=parse_fuel(t), gearbox=parse_gearbox(t), kraj=kraj, okres=okres,
            place=ad["place"], user_id="bazos:" + (ad["user"] or ""), url=ad["url"],
            private=user_ads < 3 and not DEALER_RE.search(t),
        )
        kw = KW_RE.search(t)
        car["kw"] = int(kw.group(1)) if kw and 30 <= int(kw.group(1)) <= 250 else None
        # predbežne: ak to vôbec má zmysel, otvoríme detail (celý popis)
        quick_ok = (kraj and area_ok(kraj, okres) and C.BUY_MIN <= ad["price"] <= C.BUY_MAX
                    and car["private"] and not EXCLUDE_RE.search(t))
        if quick_ok and detail_budget[0] > 0:
            detail_budget[0] -= 1
            full = bazos_detail_text(ad["url"])
            if full:
                car["text"] = full
                t = norm(ad["title"] + " " + full)
                car["year"] = parse_year(norm(ad["title"]), t) or car["year"]
                car["km"] = parse_km(t) or car["km"]
                car["fuel"] = parse_fuel(t) or car["fuel"]
                car["gearbox"] = parse_gearbox(t)
                kw = KW_RE.search(t)
                if kw and 30 <= int(kw.group(1)) <= 250:
                    car["kw"] = int(kw.group(1))
                if DEALER_RE.search(t):
                    car["private"] = False
        elif quick_ok:
            continue    # nestihli sme detail – skúsime pri ďalšom behu
        handle_candidate(con, car, alerts, stats)
    con.commit()


# ============================================================================
# Hlavné behy
# ============================================================================
def check_deals(con):
    """Výhodné autá (aj neposlané) kontrolujeme, kedy zmiznú – kvôli štatistikám."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    rows = con.execute(
        "SELECT id, src, url FROM listings WHERE alerted_profit IS NOT NULL AND gone_at IS NULL "
        "AND first_seen >= ? AND (last_check IS NULL OR last_check < ?) ORDER BY last_check LIMIT 12",
        ((datetime.now(timezone.utc) - timedelta(days=21)).isoformat(), cutoff)).fetchall()
    for r in rows:
        delay = C.EU_DELAY if r["src"] == "eu" else C.BAZOS_DELAY
        time.sleep(random.uniform(*delay))
        try:
            hdr = ({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
                   if r["src"] == "bazos" else None)
            resp = S.get(r["url"], timeout=30, headers=hdr)
        except requests.RequestException:
            continue
        if resp.status_code in (403, 429):
            raise Blocked(f"{resp.status_code} {r['url']}")
        if r["src"] == "eu":
            alive = resp.status_code == 200 and '"advertisement":{' in resp.text
        else:
            alive = resp.status_code == 200 and "popisdetail" in resp.text
        if alive:
            con.execute("UPDATE listings SET last_check=? WHERE id=?", (now_iso(), r["id"]))
        else:
            con.execute("UPDATE listings SET gone_at=?, last_check=? WHERE id=?",
                        (now_iso(), now_iso(), r["id"]))
    con.commit()


def heartbeat(con):
    """Raz denne po 20:00 krátka správa, že bot beží."""
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    if now.hour < 20 or kv_get(con, "heartbeat") == today:
        return
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    new = con.execute("SELECT src, count(*) c FROM listings WHERE first_seen>=? GROUP BY src",
                      (since,)).fetchall()
    deals = con.execute("SELECT count(*) FROM listings WHERE first_seen>=? AND alerted_profit IS NOT NULL",
                        (since,)).fetchone()[0]
    market = con.execute("SELECT count(*) FROM market").fetchone()[0]
    per_src = ", ".join(f"{'Autobazar.eu' if r['src'] == 'eu' else 'Bazoš'} {r['c']}" for r in new) or "0"
    mode = "" if C.ALERTS_ON else " (režim zberu dát – upozornenia vypnuté)"
    tg(f"✅ Auto strážca beží{mode}. Za 24 h nových inzerátov: {per_src}; "
       f"výhodných: {deals}. Trh v databáze: {market} áut.", preview=False)
    kv_set(con, "heartbeat", today)
    con.commit()


def run():
    con = db()
    alerts, stats = [], {}
    detail_budget = [C.DETAIL_LIMIT]
    market_size = con.execute("SELECT count(*) FROM market").fetchone()[0]
    if market_size < 500:
        warn_once(con, "market_empty",
                  f"Databáza trhových cien má len {market_size} áut – pusti raz "
                  f"<code>python auto_strazca.py market</code>.", hours=24)
    guard = {"eu_raw": 0, "bazos_raw": 0}
    eu_ok = False
    if site_paused(con, "eu"):
        log("autobazar.eu – pauza po zablokovaní, preskakujem")
    else:
        try:
            eu_scan(con, alerts, stats, detail_budget, guard)
            if guard["eu_raw"] == 0:
                site_fail(con, "eu", "vracia 0 inzerátov pri všetkých modeloch (blok alebo zmena stránky)")
            else:
                eu_ok = True
                site_ok(con, "eu")
        except Blocked as e:
            log("autobazar.eu blokuje:", e)
            site_fail(con, "eu", str(e))
    if site_paused(con, "bazos"):
        log("Bazoš – pauza po zablokovaní, preskakujem")
    else:
        try:
            bazos_scan(con, alerts, stats, detail_budget, guard)
            if guard["bazos_raw"] == 0:
                site_fail(con, "bazos", "vracia 0 inzerátov (blok alebo zmena stránky)")
            else:
                site_ok(con, "bazos")
        except Blocked as e:
            log("Bazoš blokuje:", e)
            site_fail(con, "bazos", str(e))
    if eu_ok:
        try:
            market_refresh(con, C.MARKET_SEFS_PER_RUN)
        except Blocked as e:
            log("obnova trhu zablokovaná:", e)
            site_fail(con, "eu", str(e))
        try:
            check_deals(con)
        except Blocked as e:
            log("kontrola výhodných zablokovaná:", e)
    heartbeat(con)
    alerts.sort(key=lambda x: -x[0])
    if C.ALERTS_ON:
        for _, text in alerts[:C.MAX_ALERTS_PER_RUN]:
            tg(text)
            time.sleep(1)
        if len(alerts) > C.MAX_ALERTS_PER_RUN:
            tg(f"… a ďalších {len(alerts) - C.MAX_ALERTS_PER_RUN} výhodných áut (menší zisk).", preview=False)
    elif alerts:
        log(f"režim zberu dát: {len(alerts)} výhodných áut uložených bez upozornenia")
    try:
        import stats as stats_mod
        stats_mod.maybe_report(con)
    except Exception as e:      # report nesmie zhodiť zber dát
        log("chyba reportu:", repr(e))
    # upratovanie
    old = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    con.execute("DELETE FROM listings WHERE last_seen < ?", (old,))
    con.execute("DELETE FROM market WHERE last_seen < ?", (old,))
    con.commit()
    log(f"hotovo: {len(alerts)} upozornení | " +
        ", ".join(f"{k}: {v}" for k, v in sorted(stats.items(), key=lambda x: -x[1])[:8]))


def run_market():
    con = db()
    log("Plním databázu trhových cien z autobazar.eu – trvá to asi 30–60 minút…")
    n = market_refresh(con, None)
    cnt = con.execute("SELECT grp, count(*) c FROM market GROUP BY grp ORDER BY c DESC").fetchall()
    msg = "\n".join(f"{r['grp']}: {r['c']}" for r in cnt)
    log(f"Načítaných {n} inzerátov.\n" + msg)
    tg(f"📊 <b>Auto strážca – trh načítaný</b>\nSpolu {n} inzerátov.\n{msg}", preview=False)


def run_test():
    global DEBUG
    DEBUG = True
    con = db()
    lines = ["🔧 <b>Auto strážca – test</b>"]
    try:
        p = eu_page(eu_url("skoda", "octavia-combi"))
        recs, _ = eu_records(p, "octavia-combi")
        types = {}
        for r in recs:
            types[r.get("userSubjectType")] = types.get(r.get("userSubjectType"), 0) + 1
        lines.append(f"autobazar.eu: {len(recs)} inzerátov ✅")
        lines.append("typy predajcov: " + ", ".join(
            f"{EU_SELLER_NAMES.get(k, k)}={v}" for k, v in types.items()))
        for r in recs[:3]:
            c = eu_car(r, "Škoda Octavia")
            lines.append(f"• {c['price']} € {c['year']} {c['km']} km {c['fuel']} {c['gearbox']} "
                         f"{c['kraj']} {'súkr.' if c['private'] else 'firma'}")
    except Blocked as e:
        lines.append(f"autobazar.eu: ❌ {esc(str(e))}")
    ads = bazos_list("skoda", 0)
    lines.append(f"Bazoš: {len(ads)} inzerátov {'✅' if ads else '❌'}")
    for ad in ads[:5]:
        t = norm(ad["title"] + " " + ad["text"])
        lines.append(f"• {ad['price']} € | {bazos_group('skoda', ad['title'])} | r.{parse_year(norm(ad['title']), t)} "
                     f"| {parse_km(t)} km | {parse_fuel(t)} | {psc_to_kraj(ad['psc'])}")
    m = con.execute("SELECT count(*) FROM market").fetchone()[0]
    lines.append(f"Databáza trhu: {m} áut")
    text = "\n".join(lines)
    print(re.sub(r"<[^>]+>", "", text))
    tg(text, preview=False)


def single_instance(wait):
    """Zabráni dvom behom naraz (inak 'database is locked').
    Bežný beh: ak iný ešte beží, preskočí sa. Ručné príkazy počkajú."""
    import fcntl
    f = open(os.path.join(BASE, "auto.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        if not wait:
            log("predchádzajúci beh ešte nedobehol – tento preskakujem")
            sys.exit(0)
        log("čakám, kým dobehne práve bežiaci beh bota…")
        fcntl.flock(f, fcntl.LOCK_EX)
    return f


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    _lock = single_instance(wait=cmd != "run")
    if cmd == "market":
        run_market()
    elif cmd == "report":
        import stats
        stats.send_report(db(), monthly=len(sys.argv) > 2 and sys.argv[2] == "mesiac", force=True)
    elif cmd == "test":
        run_test()
    else:
        try:
            run()
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                warn_once(db(), "crash", f"Beh spadol: <code>{esc(repr(e))[:300]}</code>\n"
                          f"Bot to skúsi znova o 15 min. Ak to príde opakovane, pošli mi log.")
            except Exception:
                pass
