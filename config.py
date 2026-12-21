# -*- coding: utf-8 -*-
"""Nastavenia Auto strážcu. Všetko, čo sa dá meniť, je tu."""
import os

# --- Telegram (hodnoty sa berú z ~/.auto_env) -------------------------------
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Upozornenia na výhodné autá: 0 = len zbiera dáta (štatistiky), 1 = posiela upozornenia.
# Zapína sa v ~/.auto_env riadkom: export AUTO_ALERTS=1
ALERTS_ON = os.environ.get("AUTO_ALERTS", "0") == "1"

# Telegram bot na štatistiky (samostatný chat)
STATS_TOKEN = os.environ.get("STATS_TOKEN", "")
STATS_CHAT_ID = os.environ.get("STATS_CHAT_ID", "") or TELEGRAM_CHAT_ID
STATS_WEEKDAY = 6        # 6 = nedeľa
STATS_HOUR = 19          # týždenný report po 19:00
STATS_MONTH_DAYS = 30    # celkový report po 30 dňoch zberu

# --- Čo kupujeme -------------------------------------------------------------
BUY_MIN = 800            # € – lacnejšie bývajú len diely / podvody / splátky
BUY_MAX = 6000           # € – rozpočet na jedno auto
YEAR_MIN = 2007
KM_MAX = {               # najviac km podľa paliva
    "benzin": 250_000,
    "lpg": 250_000,
    "hybrid": 250_000,
    "diesel": 300_000,
}
ONLY_PRIVATE = True      # len súkromní predajcovia

# --- Výpočet zisku -------------------------------------------------------------
MIN_PROFIT = 500         # € čistého minimálne
MIN_PROFIT_PCT = 0.12    # a zároveň aspoň 12 % z kúpnej ceny
ASK_TO_SALE = 0.93       # ponuková cena na trhu → reálna predajná cena
DEALER_PRICE_FACTOR = 0.92  # ceny autobazárov v porovnaní zrazíme (sú nafúknuté)
RESERVE = 300            # rezerva na skryté vady (brzdy, pneu, olej, STK…)
CLEANING = 100           # umytie, tepovanie, drobnosti
PREPIS = 100             # prepis na teba (podľa kW a veku 33 – ~200 €)
NOT_REGISTERED_EXTRA = 150  # dovezené / neprihlásené auto – EK, STK, evidencia
SUSPICIOUS_RATIO = 0.45  # cena pod 45 % trhu = podozrivé (podvod, splátka, chyba)

# Minimálny počet porovnateľných inzerátov, aby sme trhovej cene verili
MIN_COMPS = 6
MARKET_MAX_AGE_DAYS = 45

# Odhad nákladov na cestu tam a späť z Prievidze (benzín + čas), podľa kraja
TRAVEL = {
    "Trenčiansky kraj": 30,
    "Nitriansky kraj": 60,
    "Žilinský kraj": 60,
    "Banskobystrický kraj": 60,
    "Trnavský kraj": 80,
    "Bratislavský kraj": 100,
    "Prešovský kraj": 120,   # len okres Poprad
}
ALLOWED_KRAJE = set(TRAVEL)
PRESOV_ALLOWED_OKRESY = {"okres Poprad"}

# --- Odhad opráv pri drobných poruchách (€) ------------------------------------
# Kľúč = regulárny výraz (bez diakritiky, malé písmená), hodnota = (názov, cena)
REPAIRS = [
    (r"dvojhmot|zotrvacnik", ("dvojhmotný zotrvačník", 600)),
    (r"spojk", ("spojka", 450)),
    (r"rozvod", ("rozvody", 400)),
    (r"turb", ("turbo", 600)),
    (r"\bdpf\b|filter pevnych", ("DPF", 500)),
    (r"vstrekovac|vstrekov", ("vstrekovač", 400)),
    (r"alternator|generator|dynam", ("alternátor", 250)),
    (r"starter|startovac", ("štartér", 200)),
    (r"klim", ("klimatizácia", 250)),
    (r"brzd|kotuc|platnicky|dosticky", ("brzdy", 200)),
    (r"tlmic|ulozeni|silentblok|ramen|cap", ("podvozok", 250)),
    (r"bateri|akumul|aku\b", ("batéria", 100)),
    (r"vyfuk|katalyzator", ("výfuk", 250)),
    (r"pneu|gum", ("pneumatiky", 250)),
]

# --- Sledované modely ------------------------------------------------------------
# eu   = (značka, model) ako v adrese autobazar.eu
# bazos = (kategória na auto.bazos.sk, regex na nadpis, regex na vylúčenie)
MODELS = {
    "Škoda Fabia": {
        "eu": [("skoda", "fabia"), ("skoda", "fabia-combi")],
        "bazos": ("skoda", r"\bfabi", r"\brs\b"),
    },
    "Škoda Octavia": {
        "eu": [("skoda", "octavia"), ("skoda", "octavia-combi")],
        "bazos": ("skoda", r"\b(octav|oktav)", r"\b(v?rs|scout)\b"),
    },
    "Škoda Rapid": {
        "eu": [("skoda", "rapid"), ("skoda", "rapid-spaceback")],
        "bazos": ("skoda", r"\brapid\b", None),
    },
    "Škoda Roomster": {
        "eu": [("skoda", "roomster")],
        "bazos": ("skoda", r"\broomster", None),
    },
    "VW Golf": {
        "eu": [("volkswagen", "golf"), ("volkswagen", "golf-variant")],
        "bazos": ("volkswagen", r"\bgolf\b",
                  r"\b(plus|sportsvan|cabrio|kabriolet|gti|gtd|r32|golf r)\b"),
    },
    "VW Polo": {
        "eu": [("volkswagen", "polo")],
        "bazos": ("volkswagen", r"\bpolo\b", r"\bgti\b"),
    },
    "VW Passat": {
        "eu": [("volkswagen", "passat"), ("volkswagen", "passat-variant")],
        "bazos": ("volkswagen", r"\bpassat\b", r"\b(cc|alltrack)\b"),
    },
    "VW Touran": {
        "eu": [("volkswagen", "touran")],
        "bazos": ("volkswagen", r"\btouran\b", None),
    },
    "Hyundai i30": {
        "eu": [("hyundai", "i30"), ("hyundai", "i30-cw"), ("hyundai", "i30-fastback")],
        "bazos": ("hyundai", r"\bi\s?-?30\b", None),
    },
    "Hyundai ix35": {
        "eu": [("hyundai", "ix35")],
        "bazos": ("hyundai", r"\bix\s?-?35\b", None),
    },
    "Kia Ceed": {
        "eu": [("kia", "ceed")],
        "bazos": ("kia", r"\b(pro\s?)?ceed\b", r"\bxceed\b|\bgt\b"),
    },
    "Kia Sportage": {
        "eu": [("kia", "sportage")],
        "bazos": ("kia", r"\bsportage\b", None),
    },
    "Toyota Corolla": {
        "eu": [("toyota", "corolla"), ("toyota", "corolla-combi"), ("toyota", "corolla-sedan")],
        "bazos": ("toyota", r"\bcorolla\b", r"\b(verso|cross)\b"),
    },
    "Toyota Auris": {
        "eu": [("toyota", "auris"), ("toyota", "auris-touring-sports")],
        "bazos": ("toyota", r"\bauris\b", None),
    },
    "Toyota Yaris": {
        "eu": [("toyota", "yaris")],
        "bazos": ("toyota", r"\byaris\b", r"\b(cross|verso|gr)\b"),
    },
    "Honda Civic": {
        "eu": [("honda", "civic"), ("honda", "civic-tourer")],
        "bazos": ("honda", r"\bcivic\b", r"type\s?r"),
    },
    "Mazda 3": {
        "eu": [("mazda", "3")],
        "bazos": ("mazda", r"(\bmazda\s?3\b(?![.,]\d)|^3\b)", r"\bmps\b"),
    },
}

# Varianty, ktoré majú inú cenu – vylúčime ich z porovnaní aj z upozornení
EXCLUDE_VARIANTS = r"\b(v?rs|scout|gti|gtd|r32|type\s?r|alltrack|mps|cupra)\b"

# --- Sieť ---------------------------------------------------------------------------
EU_DELAY = (4, 7)        # sekundy medzi požiadavkami na autobazar.eu (ochrana proti botom)
BAZOS_DELAY = (2, 4)
BAZOS_PSC = "97101"      # stred hľadania na Bazoši (Prievidza)
BAZOS_RADIUS = 200       # km – zvyšok dofiltruje PSČ
BAZOS_PAGES = 2          # koľko strán (po 40) na značku pri každom behu
DETAIL_LIMIT = 30        # max. otvorených detailov za jeden beh
MARKET_SEFS_PER_RUN = 2  # koľko modelov z trhu obnoviť pri každom behu
MARKET_PAGES = 30        # max. strán (po 20) na model pri obnove trhu
MARKET_PRICE_MAX = 10000 # do akej ceny sťahujeme porovnávacie autá
MAX_ALERTS_PER_RUN = 12
BLOCK_PAUSE_MIN = 60     # po zablokovaní necháme stránku na pokoji (minúty)
