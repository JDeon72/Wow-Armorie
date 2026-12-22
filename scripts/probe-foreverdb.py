#!/usr/bin/env python3
"""Enregistre de vraies réponses ForeverDB dans tests/fixtures/foreverdb/.

À lancer UNE FOIS, depuis une machine qui accède à foreverdb.net (le homelab),
avec la clé dans l'environnement :

    FOREVERDB_API_KEY=fdb_... python scripts/probe-foreverdb.py

Pourquoi : la page développeurs décrit les endpoints mais pas les noms de champs
des réponses. Ces fichiers servent à écrire (et tester) les adaptateurs contre
les vrais schémas, au lieu de les deviner. ~12 requêtes (quota gratuit : 5 000/jour).
La clé n'est jamais écrite dans les fichiers produits.
"""
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "api"))
import foreverdb as F  # noqa: E402

OUT = os.path.join(HERE, "..", "tests", "fixtures", "foreverdb")

# (nom du fichier, chemin, paramètres) — identifiants tirés de l'export de Katet.
PROBES = [
    ("meta", "meta", None),
    ("item-robe-lin-6241", "items/6241", None),
    ("items-search-lin", "items", {"q": "lin", "limit": 3}),
    ("items-slot-tete-niv10", "items", {"slot": 1, "minLevel": 8, "maxLevel": 12, "quality": 2, "limit": 5}),
    ("spell-chatiment-r2-591", "spells/591", None),
    ("class-priest", "classes/priest", None),
    ("professions", "professions", None),
    ("profession-tailoring", "professions/tailoring", {"limit": 5}),
    ("quest-rapports-291", "quests/291", None),
    ("dungeons", "dungeons", {"limit": 5}),
    ("vendors", "vendors", {"limit": 3}),
    ("zones", "zones", {"limit": 3}),
]


def main() -> int:
    key = os.environ.get("FOREVERDB_API_KEY", "").strip()
    if not key:
        print("FOREVERDB_API_KEY manquante.", file=sys.stderr)
        return 2
    os.makedirs(OUT, exist_ok=True)
    client = F.ForeverDB(sqlite3.connect(":memory:"), key, minute_limit=20)
    failed = 0
    for name, path, params in PROBES:
        res = client.request(path, params, ttl=1)
        if res is None:
            print(f"  ÉCHEC  {name}  ({path})")
            failed += 1
            continue
        res.pop("_cache", None)
        with open(os.path.join(OUT, name + ".json"), "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=2)
        print(f"  ok     {name}")
    print(f"Quota du jour utilisé par ce script : {client.usage_today()['requests']} requêtes.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
