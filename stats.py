# -*- coding: utf-8 -*-
"""
Auto štatistiky – počíta z dát, ktoré zbiera Auto strážca, a posiela reporty
do samostatného Telegram bota (STATS_TOKEN).

  týždenne:  nedeľa po 19:00 – posledných 7 dní + priebežné súhrny
  mesačne:   raz po 30 dňoch zberu – celkový report
Ručne:      python auto_strazca.py report          (týždenný hneď)
            python auto_strazca.py report mesiac   (celkový hneď)
"""
import os
import statistics
from datetime import datetime, timedelta, timezone

import requests

import config as C

BASE = os.path.dirname(os.path.abspath(__file__))
REPORT_DIR = os.path.join(BASE, "reporty")

YEAR_BUCKETS = [(2005, 2009, "05–09"), (2010, 2012, "10–12"), (2013, 2015, "13–15"),
                (2016, 2018, "16–18"), (2019, 2030, "19+")]
KM_BUCKETS = [(0, 149_999, "do 150k"), (150_000, 199_999, "150–200k"),
              (200_000, 249_999, "200–250k"), (250_000, 10**7, "250k+")]
RATIO_BUCKETS = [(0.0, 0.80, "pod 80 %"), (0.80, 0.90, "80–90 %"), (0.90, 1.00, "90–100 %"),
                 (1.00, 1.10, "100–110 %"), (1.10, 99, "nad 110 %")]


# ----------------------------------------------------------------------------
def now():
    return datetime.now(timezone.utc)


def dt(s):
    return datetime.fromisoformat(s) if s else None


def days(a, b):
    return (b - a).total_seconds() / 86400


def med(xs):
    return statistics.median(xs) if xs else None


def pct(a, b):
    return f"{round(100 * a / b)} %" if b else "–"


def eur(x):
    return "–" if x is None else f"{int(round(x)):,} €".replace(",", " ")


def num(x, d=1):
    return "–" if x is None else f"{x:.{d}f}"


def bucket(v, buckets):
    for lo, hi, name in buckets:
        if lo <= v <= hi if isinstance(lo, int) else lo <= v < hi:
            return name
    return None


# ----------------------------------------------------------------------------
# Telegram (samostatný bot na štatistiky)
# ----------------------------------------------------------------------------
def _bot():
    token = C.STATS_TOKEN or C.TELEGRAM_TOKEN
    return token, C.STATS_CHAT_ID


def tg_send(text):
    token, chat = _bot()
    if not token or not chat:
        print(text)
        return
    for part in split_msg(text):
        try:
            requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": part, "parse_mode": "HTML",
                                "disable_web_page_preview": "true"}, timeout=20)
        except requests.RequestException as e:
            print("Telegram chyba", e)


def tg_doc(path, caption):
    token, chat = _bot()
    if not token or not chat:
        print("dokument:", path)
        return
    try:
        with open(path, "rb") as f:
            requests.post(f"https://api.telegram.org/bot{token}/sendDocument",
                          data={"chat_id": chat, "caption": caption},
                          files={"document": (os.path.basename(path), f, "text/html")}, timeout=60)
    except requests.RequestException as e:
        print("Telegram chyba", e)


def split_msg(text, limit=3900):
    parts, cur = [], ""
    for block in text.split("\n\n"):
        if len(cur) + len(block) + 2 > limit and cur:
            parts.append(cur)
            cur = ""
        cur += ("\n\n" if cur else "") + block
    if cur:
        parts.append(cur)
    return parts


# ----------------------------------------------------------------------------
# Výpočty
# ----------------------------------------------------------------------------
def load(con):
    rows = [dict(r) for r in con.execute("SELECT * FROM market")]
    for r in rows:
        r["fs"] = dt(r.get("first_seen"))
        r["ls"] = dt(r.get("last_seen"))
        r["ga"] = dt(r.get("gone_at"))
        r["fd"] = dt(r.get("first_drop_at"))
    mark_relisted(rows)
    for r in rows:
        # odhad zmiznutia = stred medzi posledným videním a prechodom, keď chýbal
        r["gone_est"] = (r["ls"] + (r["ga"] - r["ls"]) / 2) if (r["ga"] and r["ls"]) else None
        r["sold"] = bool(r["gone_est"]) and not r["relisted"]
        r["life"] = days(r["fs"], r["gone_est"]) if (r["sold"] and r["fs"]) else None
    return rows


def mark_relisted(rows):
    """Zmiznuté auto, ktoré sa do 10 dní objaví znova (rovnaký model, rok, ~km), nie je predané."""
    by_key = {}
    for r in rows:
        by_key.setdefault((r["grp"], r["year"], r["fuel"]), []).append(r)
    for r in rows:
        r["relisted"] = False
        if not r["ga"]:
            continue
        for o in by_key.get((r["grp"], r["year"], r["fuel"]), []):
            if o is r or not o["fs"] or abs((o["km"] or 0) - (r["km"] or 0)) > 3000:
                continue
            if r["ga"] - timedelta(days=1) <= o["fs"] <= r["ga"] + timedelta(days=10):
                r["relisted"] = True
                break


def new_rows(rows, since=None, private=None):
    out = [r for r in rows if not r.get("preexisting") and r["fs"]]
    if since:
        out = [r for r in out if r["fs"] >= since]
    if private is not None:
        out = [r for r in out if bool(r.get("private")) == private]
    return out


def sold_within(r, d):
    return r["sold"] and r["life"] is not None and r["life"] <= d


def speed_table(rows, private=True):
    """Rýchlosť predaja podľa modelu (len autá, ktoré pribudli počas sledovania)."""
    t = now()
    out = []
    for grp in C.MODELS:
        rs = [r for r in new_rows(rows, private=private) if r["grp"] == grp
              and r["price"] and r["price"] <= C.MARKET_PRICE_MAX]
        if not rs:
            continue
        c3 = [r for r in rs if r["fs"] <= t - timedelta(days=3)]
        c7 = [r for r in rs if r["fs"] <= t - timedelta(days=7)]
        lives = [r["life"] for r in rs if r["life"] is not None]
        out.append(dict(
            grp=grp, n=len(rs), sold=sum(1 for r in rs if r["sold"]),
            med_days=med(lives),
            p3=(sum(sold_within(r, 3) for r in c3), len(c3)),
            p7=(sum(sold_within(r, 7) for r in c7), len(c7)),
        ))
    out.sort(key=lambda x: -(x["p7"][0] / x["p7"][1] if x["p7"][1] else -1))
    return out


def discount_table(rows):
    """Ako rýchlo zmiznú autá podľa ceny voči trhu (pri prvom objavení)."""
    t = now()
    out = []
    rs = [r for r in new_rows(rows) if r.get("ratio")]
    for lo, hi, name in RATIO_BUCKETS:
        b = [r for r in rs if lo <= r["ratio"] < hi]
        c1 = [r for r in b if r["fs"] <= t - timedelta(days=1)]
        c3 = [r for r in b if r["fs"] <= t - timedelta(days=3)]
        c7 = [r for r in b if r["fs"] <= t - timedelta(days=7)]
        out.append(dict(name=name, n=len(b),
                        p1=(sum(sold_within(r, 1) for r in c1), len(c1)),
                        p3=(sum(sold_within(r, 3) for r in c3), len(c3)),
                        p7=(sum(sold_within(r, 7) for r in c7), len(c7)),
                        med_days=med([r["life"] for r in b if r["life"] is not None])))
    return out


def drops_table(rows):
    """Zlacnenia: koľko predajcov znižuje cenu, o koľko a kedy."""
    t = now()
    out = []
    for priv, label in ((True, "súkromníci"), (False, "firmy")):
        rs = [r for r in new_rows(rows, private=priv) if r["fs"] <= t - timedelta(days=7)]
        dropped = [r for r in rs if (r.get("price_drops") or 0) > 0 and r["fd"]]
        drop_pct = [100 * (r["first_price"] - r["min_price"]) / r["first_price"]
                    for r in dropped if r.get("first_price") and r.get("min_price")]
        to_drop = [days(r["fs"], r["fd"]) for r in dropped]
        sold_after = [r for r in dropped if r["sold"] and r["gone_est"] and r["gone_est"] >= r["fd"]
                      and days(r["fd"], r["gone_est"]) <= 7]
        out.append(dict(label=label, n=len(rs), dropped=len(dropped),
                        med_pct=med(drop_pct), med_days=med(to_drop),
                        sold_after=len(sold_after)))
    return out


def price_grid(rows, since):
    """Mediánové ceny: model × ročník × km (aktívne alebo nedávno videné autá)."""
    rs = [r for r in rows if r["ls"] and r["ls"] >= since and r["price"]]
    grid = {}
    for r in rs:
        yb = bucket(r["year"], YEAR_BUCKETS)
        kb = bucket(r["km"] or 0, KM_BUCKETS)
        if not yb or not kb:
            continue
        p = r["price"] * (1 if r.get("private") else C.DEALER_PRICE_FACTOR)
        grid.setdefault(r["grp"], {}).setdefault((yb, kb), []).append(p)
    return grid


def model_prices(rows, since):
    out = []
    for grp in C.MODELS:
        rs = [r for r in rows if r["grp"] == grp and r["ls"] and r["ls"] >= since and r["price"]]
        priv = [r["price"] for r in rs if r.get("private")]
        out.append(dict(grp=grp, n=len(rs), med_priv=med(priv), n_priv=len(priv),
                        med_all=med([r["price"] for r in rs]),
                        med_year=med([r["year"] for r in rs]),
                        med_km=med([r["km"] for r in rs if r["km"]])))
    return out


def virtual_deals(con, since):
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM listings WHERE alerted_profit IS NOT NULL AND first_seen >= ? "
        "ORDER BY alerted_profit DESC", (since.isoformat(),))]
    t = now()
    for r in rows:
        fs, ga = dt(r["first_seen"]), dt(r.get("gone_at"))
        r["hours"] = (ga - fs).total_seconds() / 3600 if ga else None
        r["age_h"] = (t - fs).total_seconds() / 3600
    return rows


def bazos_summary(con, since):
    out = []
    for grp in C.MODELS:
        rs = [r for r in con.execute(
            "SELECT price, year, km, private FROM listings WHERE src='bazos' AND grp=? AND first_seen>=?",
            (grp, since.isoformat()))]
        if not rs:
            continue
        priv = [r["price"] for r in rs if r["private"]]
        out.append(dict(grp=grp, n=len(rs), n_priv=len(priv), med_priv=med(priv)))
    return out


# ----------------------------------------------------------------------------
# Report
# ----------------------------------------------------------------------------
def build(con, monthly=False):
    t = now()
    start = dt(con.execute("SELECT value FROM kv WHERE key='stats_start'").fetchone()[0])
    since = start if monthly else t - timedelta(days=7)
    rows = load(con)
    active = [r for r in rows if not r["ga"] and r["ls"] and r["ls"] >= t - timedelta(days=2)]
    new_p = new_rows(rows, since=since)
    gone_p = [r for r in rows if r["gone_est"] and r["gone_est"] >= since]
    sold_p = [r for r in gone_p if r["sold"]]
    days_running = days(start, t)

    title = "📊 <b>Auto štatistiky – celkový report</b>" if monthly else "📊 <b>Auto štatistiky – týždeň</b>"
    period = f"{since.astimezone().strftime('%d.%m.')} – {t.astimezone().strftime('%d.%m.%Y')}"
    msg = [f"{title}\n{period} · zber beží {days_running:.0f} dní"]

    msg.append(
        f"<b>Prehľad (autobazar.eu, sledované modely, do {eur(C.MARKET_PRICE_MAX)})</b>\n" +
        f"Aktívnych inzerátov: {len(active)}\n"
        f"Nových za obdobie: {len(new_p)} (súkromníci {sum(1 for r in new_p if r.get('private'))})\n"
        f"Zmiznutých: {len(gone_p)}, z toho predaných {len(sold_p)}, "
        f"znovu vložených {len(gone_p) - len(sold_p)}")

    sp = speed_table(rows, private=True)
    if sp:
        lines = [f"{'model':10}{'nové':>5}{'≤3d':>6}{'≤7d':>6}{'dní':>6}"]
        for x in sp:
            lines.append(f"{short(x['grp'])[:10]:10}{x['n']:>5}{pct(*x['p3']):>6}{pct(*x['p7']):>6}"
                         f"{num(x['med_days']):>6}")
        msg.append("<b>⏱ Rýchlosť predaja – súkromníci</b>\n"
                   "<i>% áut predaných do 3 / 7 dní od pridania, medián dní do predaja</i>\n"
                   "<pre>" + "\n".join(lines) + "</pre>")

    dtb = discount_table(rows)
    if any(x["n"] for x in dtb):
        lines = [f"{'vs trh':10}{'áut':>5}{'≤1d':>6}{'≤3d':>6}{'≤7d':>6}"]
        for x in dtb:
            lines.append(f"{x['name']:10}{x['n']:>5}{pct(*x['p1']):>6}{pct(*x['p3']):>6}{pct(*x['p7']):>6}")
        msg.append("<b>💸 Lacné autá – ako rýchlo zmiznú</b>\n"
                   "<i>cena pri pridaní voči mediánu podobných áut</i>\n"
                   "<pre>" + "\n".join(lines) + "</pre>")

    dr = drops_table(rows)
    if any(x["n"] for x in dr):
        lines = []
        for x in dr:
            lines.append(f"{x['label']}: zlacnilo {pct(x['dropped'], x['n'])} ({x['dropped']}/{x['n']}), "
                         f"medián o {num(x['med_pct'], 0)} %, po {num(x['med_days'])} d; "
                         f"po zlacnení predaných do 7 d: {pct(x['sold_after'], x['dropped'])}")
        msg.append("<b>🔻 Zlacnenia</b>\n" + "\n".join(lines))

    vd = virtual_deals(con, since)
    if vd:
        mature24 = [r for r in vd if r["age_h"] >= 24]
        g24 = sum(1 for r in mature24 if r["hours"] is not None and r["hours"] <= 24)
        lines = [f"Bot by poslal {len(vd)} upozornení. Do 24 h zmizlo {pct(g24, len(mature24))}."]
        for r in vd[:6]:
            st = (f"zmizlo po {r['hours']:.0f} h" if r["hours"] is not None else "stále online")
            src = "AB" if r["src"] == "eu" else "Bazoš"
            lines.append(f"• {esc(r['title'][:40])} – {eur(r['price'])}, zisk ~{eur(r['alerted_profit'])}, "
                         f"{st} ({src})")
        msg.append("<b>🎯 Výhodné autá (bez upozornení)</b>\n" + "\n".join(lines))

    mp = [x for x in model_prices(rows, t - timedelta(days=14)) if x["n"]]
    if mp:
        lines = [f"{'model':10}{'súkr.':>7}{'všetci':>7}{'rok':>5}{'km':>5}"]
        for x in mp:
            lines.append(f"{short(x['grp'])[:10]:10}{eur(x['med_priv']).replace(' €', ''):>7}"
                         f"{eur(x['med_all']).replace(' €', ''):>7}{num(x['med_year'], 0):>5}"
                         f"{(str(round(x['med_km'] / 1000)) + 'k') if x['med_km'] else '–':>5}")
        msg.append("<b>💶 Mediánové ceny (€, posledných 14 dní)</b>\n<pre>" + "\n".join(lines) + "</pre>")

    bz = bazos_summary(con, since)
    if bz:
        lines = [f"{x['grp']}: {x['n']} nových ({x['n_priv']} súkr.), medián súkr. {eur(x['med_priv'])}"
                 for x in bz]
        msg.append("<b>🟢 Bazoš (800 – 6 000 €, do 200 km)</b>\n" + "\n".join(lines))

    if days_running < 7:
        msg.append("<i>Dáta sa ešte len zbierajú – rýchlosť predaja a zľavy budú spoľahlivé "
                   "až po 1–2 týždňoch.</i>")
    msg.append("<i>„Predané“ = inzerát zmizol a do 10 dní sa neobjavil znova. Zmazané inzeráty "
               "bez predaja sa od predaných nedajú úplne odlíšiť.</i>")

    html = build_html(rows, t, since, monthly, sp, dtb, dr, vd, bz)
    return "\n\n".join(msg), html


def short(grp):
    """Krátky názov modelu do úzkych tabuliek na mobile."""
    return grp if grp.startswith("Mazda") else grp.split(" ", 1)[1]


def esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_html(rows, t, since, monthly, sp, dtb, dr, vd, bz):
    grid = price_grid(rows, t - timedelta(days=30))
    css = ("body{font-family:system-ui,sans-serif;margin:16px;color:#222}"
           "table{border-collapse:collapse;margin:8px 0 24px}td,th{border:1px solid #ccc;padding:4px 8px;"
           "text-align:right;font-size:14px}th{background:#f2f2f2}td:first-child,th:first-child{text-align:left}"
           "h2{margin-top:28px}small{color:#666}")
    h = [f"<!DOCTYPE html><html lang='sk'><head><meta charset='utf-8'><meta name='viewport' "
         f"content='width=device-width,initial-scale=1'><title>Auto štatistiky</title><style>{css}</style>"
         f"</head><body><h1>Auto štatistiky – {'celkový report' if monthly else 'týždeň'}</h1>"
         f"<small>{since.astimezone():%d.%m.%Y} – {t.astimezone():%d.%m.%Y %H:%M}</small>"]

    h.append("<h2>Mediánové ceny podľa ročníka a km (posledných 30 dní)</h2>"
             "<small>Ceny firiem znížené o 8 % (porovnateľné so súkromnými). V zátvorke počet áut.</small>")
    for grp in C.MODELS:
        g = grid.get(grp)
        if not g:
            continue
        h.append(f"<h3>{grp}</h3><table><tr><th>ročník \\ km</th>" +
                 "".join(f"<th>{k[2]}</th>" for k in KM_BUCKETS) + "</tr>")
        for _, _, yb in YEAR_BUCKETS:
            cells = []
            for _, _, kb in KM_BUCKETS:
                ps = g.get((yb, kb), [])
                cells.append(f"<td>{eur(med(ps))} <small>({len(ps)})</small></td>" if len(ps) >= 3
                             else f"<td><small>{len(ps) or ''}</small></td>")
            h.append(f"<tr><td>{yb}</td>{''.join(cells)}</tr>")
        h.append("</table>")

    h.append("<h2>Rýchlosť predaja – súkromníci</h2><table><tr><th>model</th><th>nové</th>"
             "<th>predané</th><th>do 3 dní</th><th>do 7 dní</th><th>medián dní</th></tr>")
    for x in sp:
        h.append(f"<tr><td>{x['grp']}</td><td>{x['n']}</td><td>{x['sold']}</td><td>{pct(*x['p3'])}</td>"
                 f"<td>{pct(*x['p7'])}</td><td>{num(x['med_days'])}</td></tr>")
    h.append("</table>")

    sp_d = speed_table(rows, private=False)
    h.append("<h2>Rýchlosť predaja – firmy</h2><table><tr><th>model</th><th>nové</th>"
             "<th>predané</th><th>do 3 dní</th><th>do 7 dní</th><th>medián dní</th></tr>")
    for x in sp_d:
        h.append(f"<tr><td>{x['grp']}</td><td>{x['n']}</td><td>{x['sold']}</td><td>{pct(*x['p3'])}</td>"
                 f"<td>{pct(*x['p7'])}</td><td>{num(x['med_days'])}</td></tr>")
    h.append("</table>")

    h.append("<h2>Cena voči trhu a rýchlosť zmiznutia</h2><table><tr><th>cena vs trh</th><th>áut</th>"
             "<th>do 1 dňa</th><th>do 3 dní</th><th>do 7 dní</th><th>medián dní</th></tr>")
    for x in dtb:
        h.append(f"<tr><td>{x['name']}</td><td>{x['n']}</td><td>{pct(*x['p1'])}</td><td>{pct(*x['p3'])}</td>"
                 f"<td>{pct(*x['p7'])}</td><td>{num(x['med_days'])}</td></tr>")
    h.append("</table>")

    h.append("<h2>Zlacnenia</h2><table><tr><th>predajca</th><th>áut</th><th>zlacnilo</th>"
             "<th>medián zľavy</th><th>po dňoch</th><th>predané do 7 d po zlacnení</th></tr>")
    for x in dr:
        h.append(f"<tr><td>{x['label']}</td><td>{x['n']}</td><td>{pct(x['dropped'], x['n'])}</td>"
                 f"<td>{num(x['med_pct'], 0)} %</td><td>{num(x['med_days'])}</td>"
                 f"<td>{pct(x['sold_after'], x['dropped'])}</td></tr>")
    h.append("</table>")

    h.append("<h2>Výhodné autá, ktoré by bot poslal</h2><table><tr><th>auto</th><th>cena</th>"
             "<th>odhad zisku</th><th>zdroj</th><th>stav</th></tr>")
    for r in vd[:60]:
        st = f"zmizlo po {r['hours']:.0f} h" if r["hours"] is not None else "stále online"
        h.append(f"<tr><td><a href='{esc(r['url'])}'>{esc(r['title'][:70])}</a></td><td>{eur(r['price'])}</td>"
                 f"<td>{eur(r['alerted_profit'])}</td><td>{'Autobazar.eu' if r['src'] == 'eu' else 'Bazoš'}</td>"
                 f"<td>{st}</td></tr>")
    h.append("</table>")

    if bz:
        h.append("<h2>Bazoš – nové inzeráty</h2><table><tr><th>model</th><th>nových</th><th>súkromníci</th>"
                 "<th>medián ceny súkr.</th></tr>")
        for x in bz:
            h.append(f"<tr><td>{x['grp']}</td><td>{x['n']}</td><td>{x['n_priv']}</td><td>{eur(x['med_priv'])}</td></tr>")
        h.append("</table>")
    h.append("</body></html>")
    return "\n".join(h)


def send_report(con, monthly=False, force=False):
    text, html = build(con, monthly)
    os.makedirs(REPORT_DIR, exist_ok=True)
    path = os.path.join(REPORT_DIR, f"auto_{'mesiac' if monthly else 'tyzden'}_{now().astimezone():%Y%m%d}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    tg_send(text)
    tg_doc(path, "Podrobné tabuľky (otvor v prehliadači)")


def maybe_report(con):
    t = datetime.now()
    kv = lambda k: (con.execute("SELECT value FROM kv WHERE key=?", (k,)).fetchone() or [None])[0]
    week = t.strftime("%G-W%V")
    if t.weekday() == C.STATS_WEEKDAY and t.hour >= C.STATS_HOUR and kv("stats_week") != week:
        send_report(con, monthly=False)
        con.execute("INSERT OR REPLACE INTO kv VALUES('stats_week', ?)", (week,))
        con.commit()
    start = dt(kv("stats_start"))
    if start and not kv("stats_month_sent") and now() - start >= timedelta(days=C.STATS_MONTH_DAYS) \
            and t.hour >= C.STATS_HOUR:
        send_report(con, monthly=True)
        con.execute("INSERT OR REPLACE INTO kv VALUES('stats_month_sent', ?)", (now().isoformat(),))
        con.commit()
