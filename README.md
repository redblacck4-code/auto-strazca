# Auto strážca

Hľadá autá na flip a posiela upozornenia na Telegram. Sleduje:

- **autobazar.eu** – pokrýva aj autobazar.sk a autovia.sk (je to jedna databáza),
- **auto.bazos.sk**.

Beží na Android telefóne v Termuxe, rovnako ako aukro-strazca. Samostatný repozitár
a samostatný Telegram bot, s bazos-strazca ani aukro-strazca nie je prepojený.

## Ako rozhoduje

1. Len súkromní predajcovia. Firmy spozná podľa typu účtu na autobazar.eu, podľa
   textu (odpočet DPH, leasing, splnomocnenie…) a podľa počtu inzerátov (3 a viac = firma).
2. 800 – 6 000 €, rok od 2007, benzín do 250 000 km, diesel do 300 000 km.
3. Oblasť: kraje BA, TT, TN, NR, ZA, BB a z Prešovského kraja len okres Poprad.
4. Vyradí havarované, na diely, bez STK, klepajúci motor, zlú prevodovku, neznámu poruchu.
   Drobné poruchy (spojka, rozvody, turbo, brzdy…) pripustí a odhad opravy odráta.
5. **Trhová cena** = medián podobných áut na autobazar.eu (rovnaký model, ročník ±1,
   podobné km, palivo, prevodovka, kW). Ceny autobazárov zrazí o 8 %.
6. **Zisk** = medián × 0,93 − cena − rezerva 300 € − čistenie 100 € − prepis 100 €
   − cesta (30 – 120 € podľa kraja) − oprava.
7. Upozorní, keď zisk ≥ 500 € a zároveň ≥ 12 % z ceny. Zlacnené inzeráty sleduje ďalej.

Všetky čísla sú v `config.py`.

## Inštalácia v Termuxe

1. Na GitHube si založ nový repozitár **auto-strazca** a nahraj doň tieto súbory.

2. V Telegrame si u @BotFather vytvor nového bota a skopíruj token.
   Botovi pošli ľubovoľnú správu (inak ti nemôže písať).

3. V Termuxe:
```
pkg install -y python git
pip install requests beautifulsoup4
git clone https://github.com/redblacck4-code/auto-strazca.git ~/auto-strazca
echo "export TELEGRAM_TOKEN='TVOJ_TOKEN'" > ~/.auto_env
echo "export TELEGRAM_CHAT_ID='5418336076'" >> ~/.auto_env
chmod +x ~/auto-strazca/run.sh
```

4. Test (nič nekupuje, len overí, čo vidí):
```
cd ~/auto-strazca && source ~/.auto_env && python auto_strazca.py test
```
   Na Telegram príde správa s počtom inzerátov z oboch stránok.

5. Naplnenie trhových cien (raz, trvá asi 45 minút, telefón nechaj na Wi-Fi):
```
cd ~/auto-strazca && source ~/.auto_env && python auto_strazca.py market
```

6. Spustenie natrvalo (každých 15 minút):
```
cd ~/auto-strazca && nohup ./run.sh > /dev/null 2>&1 &
```
   Aby sa spúšťal aj po reštarte telefónu, pridaj do `~/.termux/boot/strazca.sh`
   (ten istý súbor ako pre ostatné boty) riadok:
```
cd ~/auto-strazca && nohup ./run.sh > /dev/null 2>&1 &
```

## Užitočné

- Posledné behy: `tail -20 ~/auto-strazca/log.txt`
- Podrobný výpis, prečo ktoré auto vyradil: `DEBUG=1 python auto_strazca.py`
- Zastavenie: `pkill -f auto-strazca/run.sh; pkill -f auto_strazca.py`
- Každý večer po 20:00 príde správa, že bot beží.
- Ak autobazar.eu alebo Bazoš začnú blokovať, príde varovanie (najviac raz za 6 hodín).
