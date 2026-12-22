"""Client de l'API ForeverDB (https://foreverdb.net/developers).

Règles de l'API reprises ici (page développeurs consultée le 2026-11-17) :
- Clé dans l'en-tête X-API-Key, JAMAIS envoyée au navigateur ni versionnée :
  les appels partent du serveur Flask uniquement (variable d'environnement
  FOREVERDB_API_KEY).
- User-Agent qui nomme l'application obligatoire : Cloudflare refuse le
  User-Agent par défaut de urllib (403, code 1010).
- Réponses : {"data": ..., "meta": {...}} ; listes paginées (limit 1-100,
  offset).
- Gratuit : 5 000 requêtes/jour et 30/minute par compte ; au-delà 429
  (Retry-After) ou 402 (subscription_required).
- Crédit obligatoire en gratuit : lien visible « Data from ForeverDB.net »
  partout où les données sont affichées (voir CREDIT_HTML).

Ce module ne suppose AUCUN nom de champ dans les réponses (schémas non
documentés sur la page) : il renvoie data/meta tels quels. Les adaptateurs qui
lisent les champs (noms, niveaux, recettes…) sont à écrire contre de vraies
réponses, enregistrées par scripts/probe-foreverdb.py dans
tests/fixtures/foreverdb/.

Dégradation : si la clé manque, si le quota est atteint ou si l'API est en
panne, les méthodes renvoient None (ou la valeur en cache, même périmée) et le
site continue de fonctionner sans enrichissement.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

BASE_URL = "https://foreverdb.net/api/v1"
CREDIT_HTML = '<a href="https://foreverdb.net" rel="noopener">Data from ForeverDB.net</a>'
DEFAULT_USER_AGENT = "wow-armurerie/1.0 (site communautaire WoW Forever)"

# Durées de validité du cache (secondes). Les données de jeu ne changent qu'à
# chaque build : on ré-interroge /meta pour détecter un nouveau build, et un
# changement de build invalide tout le cache de données de jeu.
TTL_STATIC = 7 * 86400   # classes, professions, donjons, zones
TTL_ITEM = 30 * 86400    # objets, sorts, quêtes (par identifiant)
TTL_SEARCH = 86400       # recherches q=...
TTL_META = 3600

DAILY_SAFETY_LIMIT = 4000   # sous les 5 000 gratuits : marge pour ne jamais payer ni se faire couper
MINUTE_LIMIT = 25           # sous les 30/min

# (code de statut renvoyé → raison lisible)
STATUS_REASONS = {
    401: "clé refusée", 402: "abonnement requis (quota gratuit dépassé)",
    403: "accès refusé (User-Agent ou clé de mauvais type)", 404: "introuvable",
    429: "trop de requêtes",
}


class ForeverDBError(Exception):
    def __init__(self, message: str, status: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


Transport = Callable[[str, dict], "tuple[int, dict, bytes]"]


def urllib_transport(url: str, headers: dict, timeout: float = 10.0) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - URL fixe https
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read()


SCHEMA = """
CREATE TABLE IF NOT EXISTS fdb_cache (
    cache_key TEXT PRIMARY KEY,
    endpoint  TEXT NOT NULL,
    build     TEXT,
    fetched_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    body      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fdb_usage (
    day TEXT PRIMARY KEY,
    requests INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fdb_state (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _utc_day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


class ForeverDB:
    def __init__(
        self,
        db: sqlite3.Connection,
        api_key: str | None,
        transport: Transport | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
        clock: Callable[[], float] = time.time,
        daily_limit: int = DAILY_SAFETY_LIMIT,
        minute_limit: int = MINUTE_LIMIT,
    ) -> None:
        self.db = db
        self.api_key = (api_key or "").strip() or None
        self.transport = transport or urllib_transport
        self.user_agent = user_agent
        self.clock = clock
        self.daily_limit = daily_limit
        self.minute_limit = minute_limit
        self._recent: list[float] = []
        self._blocked_until = 0.0
        self.db.executescript(SCHEMA)

    # -- état ------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self.api_key is not None

    def _get_state(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM fdb_state WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _set_state(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO fdb_state(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.db.commit()

    def usage_today(self) -> dict:
        day = _utc_day(self.clock())
        row = self.db.execute("SELECT requests, errors FROM fdb_usage WHERE day=?", (day,)).fetchone()
        used = row[0] if row else 0
        return {"day": day, "requests": used, "errors": row[1] if row else 0,
                "limit": self.daily_limit, "remaining": max(0, self.daily_limit - used)}

    def _count(self, error: bool) -> None:
        day = _utc_day(self.clock())
        self.db.execute(
            "INSERT INTO fdb_usage(day, requests, errors) VALUES(?, 1, ?) "
            "ON CONFLICT(day) DO UPDATE SET requests=requests+1, errors=errors+excluded.errors",
            (day, 1 if error else 0))
        self.db.commit()

    # -- cache -----------------------------------------------------------
    @staticmethod
    def _key(path: str, params: dict | None) -> str:
        items = sorted((str(k), str(v)) for k, v in (params or {}).items() if v is not None)
        raw = path + "?" + urllib.parse.urlencode(items)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _cache_get(self, key: str, allow_stale: bool) -> dict | None:
        row = self.db.execute(
            "SELECT body, expires_at, build FROM fdb_cache WHERE cache_key=?", (key,)).fetchone()
        if not row:
            return None
        body, expires_at, build = row
        current = self._get_state("build")
        fresh = expires_at > self.clock() and (build is None or current is None or build == current)
        if fresh or allow_stale:
            out = json.loads(body)
            out["_cache"] = {"stale": not fresh}
            return out
        return None

    def _cache_put(self, key: str, path: str, payload: dict, ttl: int) -> None:
        now = int(self.clock())
        build = (payload.get("meta") or {}).get("build") if isinstance(payload.get("meta"), dict) else None
        self.db.execute(
            "INSERT INTO fdb_cache(cache_key, endpoint, build, fetched_at, expires_at, body) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET build=excluded.build, "
            "fetched_at=excluded.fetched_at, expires_at=excluded.expires_at, body=excluded.body",
            (key, path, str(build) if build is not None else None, now, now + ttl, json.dumps(payload)))
        self.db.commit()

    def purge_cache(self) -> int:
        n = self.db.execute("SELECT COUNT(*) FROM fdb_cache").fetchone()[0]
        self.db.execute("DELETE FROM fdb_cache")
        self.db.commit()
        return n

    # -- requêtes --------------------------------------------------------
    def _rate_ok(self) -> bool:
        now = self.clock()
        if now < self._blocked_until:
            return False
        self._recent = [t for t in self._recent if now - t < 60]
        return len(self._recent) < self.minute_limit

    def request(self, path: str, params: dict | None = None, ttl: int = TTL_ITEM) -> dict | None:
        """GET /api/v1/<path>. Renvoie {"data":…, "meta":…} ou None si indisponible.

        Ordre : cache frais → appel réseau (si clé, quotas OK) → cache périmé → None.
        """
        key = self._key(path, params)
        cached = self._cache_get(key, allow_stale=False)
        if cached is not None:
            return cached
        stale = lambda: self._cache_get(key, allow_stale=True)  # noqa: E731
        if not self.enabled:
            return stale()
        if self.usage_today()["remaining"] <= 0 or not self._rate_ok():
            return stale()

        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
        url = f"{BASE_URL}/{path.lstrip('/')}" + (f"?{query}" if query else "")
        headers = {"X-API-Key": self.api_key, "User-Agent": self.user_agent, "Accept": "application/json"}
        self._recent.append(self.clock())
        try:
            status, resp_headers, body = self.transport(url, headers)
        except Exception:  # noqa: BLE001 - réseau coupé, DNS, délai…
            self._count(error=True)
            return stale()
        self._count(error=status >= 400)

        if status == 200:
            try:
                payload = json.loads(body.decode("utf-8"))
            except ValueError:
                return stale()
            if not isinstance(payload, dict) or "data" not in payload:
                return stale()
            self._cache_put(key, path, payload, ttl)
            return payload
        if status in (429, 402):
            retry = _retry_after(resp_headers)
            self._blocked_until = self.clock() + (retry if retry else 3600 if status == 402 else 60)
        if status == 404:
            return None  # inexistant : pas de repli sur un cache périmé
        return stale()

    # -- méthodes pratiques (sans hypothèse sur les champs) ---------------
    def meta(self) -> dict | None:
        """Build du jeu et totaux ; un nouveau build invalide le cache de données."""
        out = self.request("meta", ttl=TTL_META)
        if out:
            build = _find_build(out)
            known = self._get_state("build")
            if build and known and build != known:
                self.purge_cache()
                self.request("meta", ttl=TTL_META)  # remet /meta lui-même en cache
            if build:
                self._set_state("build", build)
        return out

    def item(self, item_id: int) -> dict | None:
        return self.request(f"items/{int(item_id)}", ttl=TTL_ITEM)

    def search_items(self, q: str, **filters: Any) -> dict | None:
        params = {"q": q, "limit": filters.pop("limit", 25), **filters}
        return self.request("items", params, ttl=TTL_SEARCH)

    def spell(self, spell_id: int) -> dict | None:
        return self.request(f"spells/{int(spell_id)}", ttl=TTL_ITEM)

    def quest(self, quest_id: int) -> dict | None:
        return self.request(f"quests/{int(quest_id)}", ttl=TTL_ITEM)

    def class_data(self, name: str) -> dict | None:
        """Toutes les aptitudes (rangs, niveaux d'apprentissage) et les arbres de talents."""
        return self.request(f"classes/{urllib.parse.quote(name.lower())}", ttl=TTL_STATIC)

    def profession(self, slug: str, **filters: Any) -> dict | None:
        return self.request(f"professions/{urllib.parse.quote(slug)}", filters or None, ttl=TTL_STATIC)

    def professions(self) -> dict | None:
        return self.request("professions", ttl=TTL_STATIC)

    def dungeons(self) -> dict | None:
        return self.request("dungeons", {"limit": 100}, ttl=TTL_STATIC)

    def status(self) -> dict:
        """Pour l'onglet Admin : clé présente, quota du jour, build connu, taille du cache."""
        n = self.db.execute("SELECT COUNT(*) FROM fdb_cache").fetchone()[0]
        return {"enabled": self.enabled, "usage": self.usage_today(), "build": self._get_state("build"),
                "cache_entries": n, "credit_html": CREDIT_HTML}


def _retry_after(headers: dict) -> int | None:
    for k, v in headers.items():
        if k.lower() == "retry-after":
            try:
                return max(1, int(v))
            except (TypeError, ValueError):
                return None
    return None


def _find_build(payload: dict) -> str | None:
    """Cherche le numéro de build dans meta (la doc dit « le build du jeu » sans nommer le champ)."""
    for src in (payload.get("meta"), payload.get("data")):
        if isinstance(src, dict):
            for k in ("build", "gameBuild", "clientBuild"):
                if src.get(k) is not None:
                    return str(src[k])
    return None
