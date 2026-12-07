#!/usr/bin/env python3
"""Writes data/vic_suburbs.tsv: every Victorian suburb and town (delivery areas, no PO boxes) with its postcode, centre and whether
it's in Greater Melbourne (with the Mornington Peninsula and Geelong), for the after-call suburb check (suburbs.py) and the
listening word list's nearby suburbs (providers.stt_keyterms).

Source: Matthew Proctor's Australian postcodes list (ABS and Australia Post derived, https://www.matthewproctor.com/australian_postcodes),
the same list app/scripts/build-suburbs.py uses:
  curl -sSLo /tmp/aupc/pc.csv https://raw.githubusercontent.com/matthewproctor/australianpostcodes/master/australian_postcodes.csv
  .venv/bin/python scripts/build_vic_suburbs.py /tmp/aupc/pc.csv
"""
import csv, os, re, sys

METRO = {"Melbourne - Inner", "Melbourne - Inner East", "Melbourne - Inner South", "Melbourne - North East", "Melbourne - North West",
         "Melbourne - Outer East", "Melbourne - South East", "Melbourne - West", "Mornington Peninsula", "Geelong"}


def title(s: str) -> str:
    out = " ".join(w.capitalize() for w in s.lower().split())
    out = re.sub(r"\bMc([a-z])", lambda m: "Mc" + m.group(1).upper(), out)
    return re.sub(r"(?<=[-'])([a-z])", lambda m: m.group(1).upper(), out)


rows = {}
for r in csv.DictReader(open(sys.argv[1], encoding="utf-8")):
    if r["state"] != "VIC" or r["type"] != "Delivery Area":
        continue
    try:
        lat, lon = float(r["Lat_precise"] or r["lat"]), float(r["Long_precise"] or r["long"])
    except ValueError:
        continue
    name = title(r["locality"])
    metro = r["sa4name"] in METRO
    if name not in rows or (metro and not rows[name][3]):
        rows[name] = (r["postcode"], round(lat, 4), round(lon, 4), metro)
out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "vic_suburbs.tsv")
with open(out, "w", encoding="utf-8") as f:
    f.write("# Victorian suburbs and towns (Matthew Proctor's postcode list; scripts/build_vic_suburbs.py). name\tpostcode\tlat\tlon\tmetro\n")
    for n, (p, a, o, m) in sorted(rows.items()):
        f.write(f"{n}\t{p}\t{a}\t{o}\t{int(m)}\n")
print(len(rows), "suburbs,", sum(1 for v in rows.values() if v[3]), "in Greater Melbourne, Mornington Peninsula and Geelong")
