"""API Flask — étape 2 : comptes, import (avec historique), personnages.

Lancer en développement :
    pip install -r requirements.txt
    INVITE_CODE=mon-code ADMIN_USERNAME=moi python api/app.py
puis http://127.0.0.1:8000/fiche.html (le serveur sert aussi public/).
Reste à faire (voir CLAUDE.md) : disponibilités, synthèse, donjon, besoins de
compo, admin complet, ForeverDB.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import zlib
from urllib.parse import urlparse

from flask import Flask, g, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parser as P  # noqa: E402
import suggestions as S

MAX_IMPORT = 500_000
USERNAME_RE = re.compile(r"^[\w\- ]{3,24}$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL COLLATE NOCASE, pw_hash TEXT NOT NULL,
  created_at INTEGER NOT NULL, last_login_at INTEGER,
  is_admin INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS characters(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  name TEXT NOT NULL COLLATE NOCASE, realm TEXT NOT NULL, realm_key TEXT NOT NULL,
  class_token TEXT, race_token TEXT, faction TEXT, level INTEGER,
  role_tank INTEGER NOT NULL DEFAULT 0, role_dps INTEGER NOT NULL DEFAULT 0,
  role_healer INTEGER NOT NULL DEFAULT 0, data_json TEXT NOT NULL, imported_at INTEGER NOT NULL,
  UNIQUE(name, realm_key));
CREATE TABLE IF NOT EXISTS character_imports(
  id INTEGER PRIMARY KEY, character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
  imported_at INTEGER NOT NULL, content_hash TEXT NOT NULL, played_seconds INTEGER, level INTEGER,
  avg_ilvl REAL, money_copper INTEGER, addon_version TEXT, game_version TEXT, build INTEGER,
  raw_export_z BLOB NOT NULL, summary_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_imports ON character_imports(character_id, imported_at);
CREATE TABLE IF NOT EXISTS availability(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, weekday INTEGER NOT NULL,
  PRIMARY KEY(user_id, weekday));
CREATE TABLE IF NOT EXISTS dungeon_slots(
  weekday INTEGER NOT NULL, role TEXT NOT NULL,
  character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  PRIMARY KEY(weekday, role, character_id));
CREATE TABLE IF NOT EXISTS needs(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
  item_name TEXT NOT NULL, item_id INTEGER, quantity INTEGER NOT NULL DEFAULT 1,
  profession TEXT, note TEXT, status TEXT NOT NULL DEFAULT 'open', created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS need_offers(
  need_id INTEGER NOT NULL REFERENCES needs(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  character_id INTEGER REFERENCES characters(id) ON DELETE SET NULL, created_at INTEGER NOT NULL,
  PRIMARY KEY(need_id, user_id));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, at INTEGER NOT NULL, admin_user_id INTEGER, admin_name TEXT,
  action TEXT NOT NULL, target TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS tips(
  id INTEGER PRIMARY KEY, position INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
  updated_at INTEGER NOT NULL);
"""
DEFAULT_TIPS = (
    ("Installer l'addon", "Installe ForeverCharacterExport depuis la page CurseForge indiquée par l'admin, puis relance le jeu."),
    ("Exporter en jeu", "Tape /fce ou clique sur le bouton de la minicarte, copie tout le texte, puis colle-le dans « Importer un perso »."),
    ("Avant d'exporter", "Ouvre la banque et un maître de vol, attends la réception du temps de jeu. Exporte régulièrement pour nourrir l'historique."),
    ("Comment marche le site", "Coche les rôles de tes persos, indique tes jours de disponibilité et ton perso donjon, poste tes besoins de compo."),
)
MIGRATIONS = (  # (table, colonne, définition) : ajoutées si absentes (bases existantes)
    ("users", "must_change_password", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "dungeon_character_id", "INTEGER"),
)
ROLES = ("tank", "dps", "healer")
CAPACITY = {"tank": 1, "dps": 3, "healer": 1}
NEED_STATUS = ("open", "filled")


def clean(value, maxlen):
    """Texte saisi : coupé, espaces normalisés, échappé HTML (CLAUDE.md, section Sécurité)."""
    import html
    return html.escape(" ".join(str(value if value is not None else "").split())[:maxlen])


def parse_day(value):
    try:
        d = int(value)
    except (TypeError, ValueError):
        return None
    return d if 0 <= d <= 6 else None


def merge_sections(old, new):
    """Fusion à l'import : une section « non collectée » ou absente ne remplace pas l'ancienne."""
    out = dict(new)
    if not old:
        return out
    for sec in ("bank", "flightpaths"):
        n, o = new.get(sec), old.get(sec)
        if o is None or P.is_missing(o):
            continue
        stale_older = (sec == "flightpaths" and isinstance(n, dict) and n.get("stale")
                       and isinstance(o, dict) and (o.get("captured") or "") >= (n.get("captured") or ""))
        if n is None or P.is_missing(n) or stale_older:
            out[sec] = o
    for sec in P.EXPECTED_SECTIONS:  # collage tronqué : on garde l'ancienne section
        if sec not in out and sec in old:
            out[sec] = old[sec]
    try:  # temps de jeu non reçu dans ce nouvel export
        for k in ("total", "level"):
            nv = new["character"]["played"][k]
            if not (isinstance(nv, dict) and "seconds" in nv):
                out["character"]["played"][k] = old["character"]["played"][k]
    except (KeyError, TypeError):
        pass
    return out


def create_app(config=None):
    app = Flask(__name__, static_folder=os.path.join(os.path.dirname(__file__), "..", "public"),
                static_url_path="")
    app.config.update(
        DB=os.environ.get("DB_PATH", os.path.join(os.path.dirname(__file__), "data", "armurerie.sqlite")),
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        INVITE_CODE=os.environ.get("INVITE_CODE", ""),
        ADMIN_USERNAME=os.environ.get("ADMIN_USERNAME", ""),
        ADDON_LATEST=os.environ.get("ADDON_LATEST", "0.3.0"),
        ADDON_MIN=os.environ.get("ADDON_MIN", "0.3.0"),
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_SECURE", "0") == "1",
        MAX_CONTENT_LENGTH=MAX_IMPORT + 10_000,
    )
    app.config.update(config or {})
    os.makedirs(os.path.dirname(os.path.abspath(app.config["DB"])), exist_ok=True)
    attempts = {}

    def db():
        if "db" not in g:
            g.db = sqlite3.connect(app.config["DB"])
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys=ON")
        return g.db

    if os.environ.get("TRUST_PROXY") == "1":  # derrière SWAG/nginx : Host et IP réels
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    @app.teardown_appcontext
    def close_db(_exc):
        d = g.pop("db", None)
        if d is not None:
            d.close()

    def get_setting(key, default=None):
        r = db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def get_int(key, default, lo=1, hi=10**9):
        try:
            return min(hi, max(lo, int(get_setting(key, default))))
        except (TypeError, ValueError):
            return default

    def set_setting(key, value):
        db().execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, str(value)))

    def init_db():
        """Schéma, migrations, valeurs initiales (variables d'environnement), admin de départ. Idempotent."""
        db().executescript(SCHEMA)
        for table, col, ddl in MIGRATIONS:
            if col not in {r["name"] for r in db().execute(f"PRAGMA table_info({table})")}:
                db().execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        for key, value in (("invite_code", app.config["INVITE_CODE"]), ("registration_open", "1"),
                           ("max_import", MAX_IMPORT), ("login_max_user", 8), ("login_max_ip", 20),
                           ("addon_latest_version", app.config["ADDON_LATEST"]),
                           ("addon_min_version", app.config["ADDON_MIN"]),
                           ("addon_download_url", "https://www.curseforge.com/wow/addons/forever-character-export")):
            db().execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?,?)", (key, str(value)))
        if not db().execute("SELECT 1 FROM tips LIMIT 1").fetchone():
            db().executemany("INSERT INTO tips(position, title, body, updated_at) VALUES(?,?,?,?)",
                             [(i, t, b, int(time.time())) for i, (t, b) in enumerate(DEFAULT_TIPS)])
        if app.config["ADMIN_USERNAME"]:  # promotion au démarrage si le compte existe déjà
            db().execute("UPDATE users SET is_admin=1 WHERE username=?", (app.config["ADMIN_USERNAME"],))
        db().commit()

    with app.app_context():  # close_db doit exister avant, pour fermer cette connexion
        init_db()

    def err(message, code=400):
        return jsonify({"error": message}), code

    @app.before_request
    def csrf_and_user():
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("Origin")
            if origin and urlparse(origin).netloc != request.host:
                return err("origine refusée", 403)
        g.user = None
        uid = session.get("uid")
        if uid:
            row = db().execute("SELECT * FROM users WHERE id=? AND is_active=1", (uid,)).fetchone()
            if row:
                g.user = row
                if row["must_change_password"] and request.path not in (
                        "/api/me", "/api/logout", "/api/change-password"):
                    return err("changement de mot de passe obligatoire", 403)
            else:
                session.clear()

    def need_login():
        return None if g.user else err("connexion requise", 401)

    def public_user(u):
        return {"id": u["id"], "username": u["username"], "is_admin": bool(u["is_admin"]),
                "must_change_password": bool(u["must_change_password"])}

    # ---- comptes ---------------------------------------------------------
    @app.post("/api/register")
    def register():
        d = request.get_json(silent=True) or {}
        username, password, invite = str(d.get("username", "")).strip(), str(d.get("password", "")), str(d.get("invite", ""))
        code = get_setting("invite_code", "")
        if not code or get_setting("registration_open", "1") != "1":
            return err("inscriptions fermées", 403)
        if not hmac.compare_digest(invite.encode(), code.encode()):
            return err("code d'invitation invalide", 403)
        if not USERNAME_RE.match(username):
            return err("pseudo : 3 à 24 caractères (lettres, chiffres, espace, - ou _)")
        if len(password) < 10:
            return err("mot de passe : 10 caractères minimum")
        is_admin = int(bool(app.config["ADMIN_USERNAME"]) and username.lower() == app.config["ADMIN_USERNAME"].lower())
        try:
            cur = db().execute("INSERT INTO users(username, pw_hash, created_at, is_admin) VALUES(?,?,?,?)",
                               (username, generate_password_hash(password), int(time.time()), is_admin))
            db().commit()
        except sqlite3.IntegrityError:
            return err("ce pseudo existe déjà", 409)
        session.clear()
        session["uid"] = cur.lastrowid
        return jsonify({"user": {"id": cur.lastrowid, "username": username, "is_admin": bool(is_admin)}}), 201

    @app.post("/api/login")
    def login():
        d = request.get_json(silent=True) or {}
        username, password = str(d.get("username", "")).strip(), str(d.get("password", ""))
        now = time.time()
        keys = [("ip", request.remote_addr), ("user", username.lower())]  # limites par IP ET par pseudo
        for k in keys:
            attempts[k] = [t for t in attempts.get(k, []) if now - t < 600]
        if len(attempts[keys[0]]) >= get_int("login_max_ip", 20) or len(attempts[keys[1]]) >= get_int("login_max_user", 8):
            return err("trop de tentatives, réessayez dans quelques minutes", 429)
        row = db().execute("SELECT * FROM users WHERE username=? AND is_active=1", (username,)).fetchone()
        if not row or not check_password_hash(row["pw_hash"], password):
            for k in keys:
                attempts[k].append(now)
            return err("pseudo ou mot de passe incorrect", 401)
        db().execute("UPDATE users SET last_login_at=? WHERE id=?", (int(now), row["id"]))
        db().commit()
        session.clear()
        session["uid"] = row["id"]
        return jsonify({"user": public_user(row)})

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify({"ok": True})

    @app.get("/api/me")
    def me():
        return jsonify({"user": public_user(g.user) if g.user else None})

    # ---- personnages -----------------------------------------------------
    def row_summary(r):
        return {"id": r["id"], "name": r["name"], "realm": r["realm"], "class": r["class_token"],
                "race": r["race_token"], "faction": r["faction"], "level": r["level"],
                "owner": r["owner"], "user_id": r["user_id"], "imported_at": r["imported_at"],
                "roles": {"tank": bool(r["role_tank"]), "dps": bool(r["role_dps"]), "healer": bool(r["role_healer"])}}

    def get_char(cid):
        return db().execute("SELECT c.*, u.username AS owner FROM characters c JOIN users u ON u.id=c.user_id "
                            "WHERE c.id=?", (cid,)).fetchone()

    def can_edit(c):
        return bool(g.user and (g.user["id"] == c["user_id"] or g.user["is_admin"]))

    @app.post("/api/characters/import")
    def import_character():
        if (r := need_login()):
            return r
        raw = request.get_data(as_text=True)
        if len(raw.encode()) > get_int("max_import", MAX_IMPORT, 1000, MAX_IMPORT):
            return err("export trop volumineux (500 Ko max)", 413)
        try:
            parsed = P.parse_export(raw)
        except P.ExportError as exc:
            return err(str(exc), 400)
        check = P.check_addon_version(parsed["meta"]["addon_version"], get_setting("addon_latest_version"),
                                      get_setting("addon_min_version"))
        check["download_url"] = get_setting("addon_download_url")
        if check["status"] == "too_old":
            return jsonify({"error": f"addon trop ancien ({check['version']}) : version minimale {check['minimum']}, "
                                     "mettez l'addon à jour puis refaites l'export", "addon": check}), 422
        ident = parsed["character"]["identity"]
        name, realm_key = ident["name"], ident["realm_normalized"]
        existing = db().execute("SELECT * FROM characters WHERE name=? AND realm_key=?", (name, realm_key)).fetchone()
        if existing and existing["user_id"] != g.user["id"] and not g.user["is_admin"]:
            return err("ce personnage appartient déjà à un autre joueur", 403)
        now = int(time.time())
        data = merge_sections(json.loads(existing["data_json"]) if existing else None, parsed)
        fields = (ident["class"]["token"], ident["race"]["token"], ident["faction"], ident["level"],
                  json.dumps(data, ensure_ascii=False), now)
        if existing:
            cid = existing["id"]
            db().execute("UPDATE characters SET class_token=?, race_token=?, faction=?, level=?, data_json=?, "
                         "imported_at=? WHERE id=?", (*fields, cid))
        else:
            cid = db().execute("INSERT INTO characters(user_id, name, realm, realm_key, class_token, race_token, "
                               "faction, level, data_json, imported_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                               (g.user["id"], name, ident["realm"], realm_key, *fields)).lastrowid
        digest = hashlib.sha256("\n".join(l.rstrip() for l in raw.splitlines()).encode()).hexdigest()
        last = db().execute("SELECT content_hash FROM character_imports WHERE character_id=? "
                            "ORDER BY imported_at DESC, id DESC LIMIT 1", (cid,)).fetchone()
        added = not (last and last["content_hash"] == digest)  # identique au DERNIER import seulement
        if added:
            s = P.summarize(parsed)
            db().execute("INSERT INTO character_imports(character_id, imported_at, content_hash, played_seconds, "
                         "level, avg_ilvl, money_copper, addon_version, game_version, build, raw_export_z, summary_json) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (cid, now, digest, s["played_seconds"], s["level"], s["avg_ilvl"], s["money_copper"],
                          s["addon_version"], s["game_version"], s["build"], zlib.compress(raw.encode()),
                          json.dumps(s, ensure_ascii=False)))
        db().commit()
        return jsonify({"character_id": cid, "created": existing is None, "history_added": added,
                        "warnings": parsed["warnings"], "addon": check}), (201 if existing is None else 200)

    @app.get("/api/characters")
    def list_characters():
        if (r := need_login()):
            return r
        rows = db().execute("SELECT c.*, u.username AS owner FROM characters c JOIN users u ON u.id=c.user_id "
                            "ORDER BY u.username, c.name").fetchall()
        return jsonify({"characters": [row_summary(x) for x in rows]})

    @app.get("/api/characters/<int:cid>")
    def get_character(cid):
        if (r := need_login()):
            return r
        c = get_char(cid)
        if not c:
            return err("personnage introuvable", 404)
        n = db().execute("SELECT COUNT(*) FROM character_imports WHERE character_id=?", (cid,)).fetchone()[0]
        parsed = json.loads(c["data_json"])
        return jsonify({**row_summary(c), "can_edit": can_edit(c), "history_count": n,
                        "parsed": parsed, "suggestions": S.suggest(parsed)})

    @app.get("/api/characters/<int:cid>/history")
    def character_history(cid):
        if (r := need_login()):
            return r
        if not get_char(cid):
            return err("personnage introuvable", 404)
        rows = db().execute("SELECT id, imported_at, level, avg_ilvl, played_seconds, money_copper, addon_version, "
                            "game_version, build FROM character_imports WHERE character_id=? "
                            "ORDER BY imported_at, id", (cid,)).fetchall()
        return jsonify({"imports": [dict(x) for x in rows]})

    @app.put("/api/characters/<int:cid>")
    def update_roles(cid):
        if (r := need_login()):
            return r
        c = get_char(cid)
        if not c:
            return err("personnage introuvable", 404)
        if not can_edit(c):
            return err("modification réservée au propriétaire", 403)
        roles = (request.get_json(silent=True) or {}).get("roles") or {}
        db().execute("UPDATE characters SET role_tank=?, role_dps=?, role_healer=? WHERE id=?",
                     (int(bool(roles.get("tank"))), int(bool(roles.get("dps"))), int(bool(roles.get("healer"))), cid))
        db().commit()
        return jsonify({"ok": True})

    @app.delete("/api/characters/<int:cid>")
    def delete_character(cid):
        if (r := need_login()):
            return r
        c = get_char(cid)
        if not c:
            return err("personnage introuvable", 404)
        if not can_edit(c):
            return err("suppression réservée au propriétaire", 403)
        db().execute("DELETE FROM characters WHERE id=?", (cid,))
        db().commit()
        return jsonify({"ok": True})

    # ---- joueurs et disponibilités ----------------------------------------
    def body():
        d = request.get_json(silent=True)
        return d if isinstance(d, dict) else {}

    def user_days(uid):
        return [r[0] for r in db().execute("SELECT weekday FROM availability WHERE user_id=? ORDER BY weekday", (uid,))]

    @app.get("/api/users")
    def list_users():
        if (r := need_login()):
            return r
        rows = db().execute("SELECT u.id, u.username, u.dungeon_character_id, "
                            "(SELECT COUNT(*) FROM characters c WHERE c.user_id=u.id) AS n_chars "
                            "FROM users u WHERE u.is_active=1 ORDER BY u.username COLLATE NOCASE").fetchall()
        users = [{"id": x["id"], "username": x["username"], "characters": x["n_chars"],
                  "dungeon_character_id": x["dungeon_character_id"], "days": user_days(x["id"])} for x in rows]
        users.sort(key=lambda u: u["id"] != g.user["id"])  # le joueur connecté en premier
        return jsonify({"users": users})

    @app.get("/api/users/<username>")
    def get_user(username):
        if (r := need_login()):
            return r
        u = db().execute("SELECT id, username, dungeon_character_id FROM users WHERE username=? AND is_active=1",
                         (username,)).fetchone()
        if not u:
            return err("joueur introuvable", 404)
        chars = db().execute("SELECT c.*, ? AS owner FROM characters c WHERE c.user_id=? ORDER BY c.name",
                             (u["username"], u["id"])).fetchall()
        return jsonify({"id": u["id"], "username": u["username"], "days": user_days(u["id"]),
                        "dungeon_character_id": u["dungeon_character_id"],
                        "characters": [row_summary(c) for c in chars]})

    @app.get("/api/availability")
    def get_availability():
        if (r := need_login()):
            return r
        return jsonify({"days": user_days(g.user["id"]), "dungeon_character_id": g.user["dungeon_character_id"]})

    @app.put("/api/availability")
    def put_availability():
        if (r := need_login()):
            return r
        d = body()
        days = d.get("days", [])
        if not isinstance(days, list) or len(days) > 7:
            return err("jours invalides")
        parsed = {parse_day(x) for x in days}
        if None in parsed:
            return err("jours invalides (0 = lundi … 6 = dimanche)")
        cid = d.get("dungeon_character_id")
        if cid is not None:
            c = get_char(cid) if isinstance(cid, int) and not isinstance(cid, bool) else None
            if not c or c["user_id"] != g.user["id"]:
                return err("personnage donjon : il doit t'appartenir", 400)
        db().execute("DELETE FROM availability WHERE user_id=?", (g.user["id"],))
        db().executemany("INSERT INTO availability(user_id, weekday) VALUES(?,?)",
                         [(g.user["id"], x) for x in sorted(parsed)])
        db().execute("UPDATE users SET dungeon_character_id=? WHERE id=?", (cid, g.user["id"]))
        if parsed != set(range(7)):  # un joueur indisponible un jour ne peut plus y occuper de place
            db().execute("DELETE FROM dungeon_slots WHERE user_id=? AND weekday NOT IN (%s)"
                         % ",".join("?" * len(parsed)) if parsed else
                         "DELETE FROM dungeon_slots WHERE user_id=?",
                         (g.user["id"], *sorted(parsed)))
        db().commit()
        return jsonify({"ok": True})

    # ---- synthèse ---------------------------------------------------------
    def avg_ilvl_of(data_json):
        try:
            v = json.loads(data_json)["equipment"]["computed"]["avg_ilvl"]
            return v if isinstance(v, (int, float)) else None
        except (KeyError, TypeError, ValueError):
            return None

    @app.get("/api/synthese")
    def synthese():
        if (r := need_login()):
            return r
        rows = db().execute("SELECT c.*, u.username AS owner FROM characters c JOIN users u ON u.id=c.user_id "
                            "ORDER BY u.username, c.name").fetchall()
        by_class, by_faction, by_player, levels = {}, {}, {}, {}
        table = []
        for x in rows:
            by_class[x["class_token"]] = by_class.get(x["class_token"], 0) + 1
            by_faction[x["faction"]] = by_faction.get(x["faction"], 0) + 1
            by_player[x["owner"]] = by_player.get(x["owner"], 0) + 1
            lv = x["level"] or 0
            band = f"{(lv // 10) * 10 or 1}-{(lv // 10) * 10 + 9}"
            levels[band] = levels.get(band, 0) + 1
            table.append({**row_summary(x), "avg_ilvl": avg_ilvl_of(x["data_json"])})
        return jsonify({"total": len(rows), "by_class": by_class, "by_faction": by_faction,
                        "by_player": by_player, "levels": levels, "characters": table})

    # ---- donjon -------------------------------------------------------------
    @app.get("/api/dungeon")
    def get_dungeon():
        if (r := need_login()):
            return r
        day = parse_day(request.args.get("day"))
        if day is None:
            return err("jour invalide (0 = lundi … 6 = dimanche)")
        rows = db().execute("SELECT c.*, u.username AS owner FROM characters c JOIN users u ON u.id=c.user_id "
                            "JOIN availability a ON a.user_id=u.id AND a.weekday=? WHERE u.is_active=1 "
                            "ORDER BY c.name", (day,)).fetchall()
        slots = {(s["role"], s["character_id"]) for s in db().execute(
            "SELECT role, character_id FROM dungeon_slots WHERE weekday=?", (day,))}
        out, missing = {}, {}
        for role in ROLES:
            chosen = [row_summary(x) for x in rows if x["role_" + role] and (role, x["id"]) in slots]
            out[role] = {"capacity": CAPACITY[role], "selected": chosen,
                         "eligible": [row_summary(x) for x in rows if x["role_" + role]]}
            missing[role] = max(0, CAPACITY[role] - len(chosen))
        return jsonify({"day": day, "roles": out, "missing": missing, "complete": not any(missing.values())})

    @app.put("/api/dungeon")
    def put_dungeon():
        if (r := need_login()):
            return r
        d = body()
        day, role, cid = parse_day(d.get("day")), d.get("role"), d.get("character_id")
        if day is None or role not in ROLES or not isinstance(cid, int) or isinstance(cid, bool):
            return err("requête invalide")
        selected = bool(d.get("selected", True))
        c = get_char(cid)
        if not c:
            return err("personnage introuvable", 404)
        if not selected:
            db().execute("DELETE FROM dungeon_slots WHERE weekday=? AND role=? AND character_id=?", (day, role, cid))
            db().commit()
            return jsonify({"ok": True})
        if not c["role_" + role]:
            return err("ce personnage n'a pas ce rôle coché")
        if not db().execute("SELECT 1 FROM availability WHERE user_id=? AND weekday=?", (c["user_id"], day)).fetchone():
            return err("ce joueur n'est pas disponible ce jour-là")
        if db().execute("SELECT 1 FROM dungeon_slots WHERE weekday=? AND user_id=?", (day, c["user_id"])).fetchone():
            return err("ce joueur occupe déjà une place ce jour-là", 409)
        n = db().execute("SELECT COUNT(*) FROM dungeon_slots WHERE weekday=? AND role=?", (day, role)).fetchone()[0]
        if n >= CAPACITY[role]:
            return err("cette place est déjà prise", 409)
        db().execute("INSERT INTO dungeon_slots(weekday, role, character_id, user_id) VALUES(?,?,?,?)",
                     (day, role, cid, c["user_id"]))
        db().commit()
        return jsonify({"ok": True})

    # ---- besoins de compo -----------------------------------------------------
    def need_dict(n, offers):
        return {"id": n["id"], "user_id": n["user_id"], "owner": n["owner"], "character_id": n["character_id"],
                "character": n["char_name"], "item_name": n["item_name"], "item_id": n["item_id"],
                "quantity": n["quantity"], "profession": n["profession"], "note": n["note"],
                "status": n["status"], "created_at": n["created_at"], "offers": offers}

    @app.get("/api/needs")
    def list_needs():
        if (r := need_login()):
            return r
        where, args = [], []
        for param, col in (("character_id", "n.character_id"), ("user_id", "n.user_id")):
            if request.args.get(param):
                try:
                    args.append(int(request.args[param]))
                except ValueError:
                    return err("filtre invalide")
                where.append(f"{col}=?")
        if request.args.get("profession"):
            where.append("n.profession=? COLLATE NOCASE")
            args.append(clean(request.args["profession"], 40))
        if request.args.get("status"):
            if request.args["status"] not in NEED_STATUS:
                return err("statut invalide")
            where.append("n.status=?")
            args.append(request.args["status"])
        rows = db().execute("SELECT n.*, u.username AS owner, c.name AS char_name FROM needs n "
                            "JOIN users u ON u.id=n.user_id LEFT JOIN characters c ON c.id=n.character_id"
                            + (" WHERE " + " AND ".join(where) if where else "")
                            + " ORDER BY (n.status='open') DESC, n.created_at DESC", args).fetchall()
        offers = {}
        if rows:
            ids = [x["id"] for x in rows]
            for o in db().execute("SELECT o.need_id, o.user_id, u.username, o.character_id, c.name AS char_name "
                                  "FROM need_offers o JOIN users u ON u.id=o.user_id "
                                  "LEFT JOIN characters c ON c.id=o.character_id WHERE o.need_id IN (%s)"
                                  % ",".join("?" * len(ids)), ids):
                offers.setdefault(o["need_id"], []).append(
                    {"user_id": o["user_id"], "username": o["username"],
                     "character_id": o["character_id"], "character": o["char_name"]})
        return jsonify({"needs": [need_dict(x, offers.get(x["id"], [])) for x in rows]})

    def get_need(nid):
        return db().execute("SELECT n.*, u.username AS owner, c.name AS char_name FROM needs n "
                            "JOIN users u ON u.id=n.user_id LEFT JOIN characters c ON c.id=n.character_id "
                            "WHERE n.id=?", (nid,)).fetchone()

    def need_fields(d, require_all):
        """Valide et nettoie les champs d'un besoin. Retourne (champs, erreur)."""
        out = {}
        if require_all or "item_name" in d:
            name = clean(d.get("item_name"), 120)
            if not name:
                return None, "nom d'objet requis"
            out["item_name"] = name
        if require_all or "quantity" in d:
            q = d.get("quantity", 1)
            if not isinstance(q, int) or isinstance(q, bool) or not 1 <= q <= 9999:
                return None, "quantité : entier de 1 à 9999"
            out["quantity"] = q
        if "profession" in d:
            out["profession"] = clean(d["profession"], 40) or None
        if "note" in d:
            out["note"] = clean(d["note"], 300) or None
        if "item_id" in d:
            iid = d["item_id"]
            if iid is not None and (not isinstance(iid, int) or isinstance(iid, bool) or iid < 0):
                return None, "item_id invalide"
            out["item_id"] = iid
        if require_all or "character_id" in d:
            cid = d.get("character_id")
            c = get_char(cid) if isinstance(cid, int) and not isinstance(cid, bool) else None
            if not c or c["user_id"] != g.user["id"]:
                return None, "personnage destinataire : il doit t'appartenir"
            out["character_id"] = cid
        return out, None

    @app.post("/api/needs")
    def create_need():
        if (r := need_login()):
            return r
        f, e = need_fields(body(), True)
        if e:
            return err(e)
        f.setdefault("profession", None), f.setdefault("note", None), f.setdefault("item_id", None)
        cur = db().execute("INSERT INTO needs(user_id, character_id, item_name, item_id, quantity, profession, note, "
                           "created_at) VALUES(?,?,?,?,?,?,?,?)",
                           (g.user["id"], f["character_id"], f["item_name"], f["item_id"], f["quantity"],
                            f["profession"], f["note"], int(time.time())))
        db().commit()
        return jsonify({"id": cur.lastrowid}), 201

    def own_need(nid):
        """(besoin, None) si le besoin existe et peut être modifié par l'utilisateur, sinon (None, réponse)."""
        n = get_need(nid)
        if not n:
            return None, err("besoin introuvable", 404)
        if n["user_id"] != g.user["id"] and not g.user["is_admin"]:
            return None, err("réservé au demandeur", 403)
        return n, None

    @app.put("/api/needs/<int:nid>")
    def update_need(nid):
        if (r := need_login()):
            return r
        n, resp = own_need(nid)
        if resp:
            return resp
        f, e = need_fields(body(), False)
        if e:
            return err(e)
        if f:
            db().execute("UPDATE needs SET " + ", ".join(f"{k}=?" for k in f) + " WHERE id=?", (*f.values(), nid))
            db().commit()
        return jsonify({"ok": True})

    @app.delete("/api/needs/<int:nid>")
    def delete_need(nid):
        if (r := need_login()):
            return r
        n, resp = own_need(nid)
        if resp:
            return resp
        db().execute("DELETE FROM needs WHERE id=?", (nid,))
        db().commit()
        return jsonify({"ok": True})

    @app.patch("/api/needs/<int:nid>/status")
    def need_status(nid):
        if (r := need_login()):
            return r
        n, resp = own_need(nid)
        if resp:
            return resp
        st = body().get("status")
        if st not in NEED_STATUS:
            return err("statut invalide")
        db().execute("UPDATE needs SET status=? WHERE id=?", (st, nid))
        db().commit()
        return jsonify({"ok": True})

    @app.post("/api/needs/<int:nid>/offer")
    def offer_need(nid):
        if (r := need_login()):
            return r
        n = get_need(nid)
        if not n:
            return err("besoin introuvable", 404)
        if n["user_id"] == g.user["id"]:
            return err("tu ne peux pas fournir ton propre besoin")
        if n["status"] != "open":
            return err("ce besoin est déjà comblé", 409)
        cid = body().get("character_id")
        c = get_char(cid) if isinstance(cid, int) and not isinstance(cid, bool) else None
        if not c or c["user_id"] != g.user["id"]:
            return err("personnage détenteur : il doit t'appartenir")
        db().execute("INSERT OR REPLACE INTO need_offers(need_id, user_id, character_id, created_at) VALUES(?,?,?,?)",
                     (nid, g.user["id"], cid, int(time.time())))
        db().commit()
        return jsonify({"ok": True}), 201

    @app.delete("/api/needs/<int:nid>/offer")
    def withdraw_offer(nid):
        if (r := need_login()):
            return r
        db().execute("DELETE FROM need_offers WHERE need_id=? AND user_id=?", (nid, g.user["id"]))
        db().commit()
        return jsonify({"ok": True})

    # ---- mot de passe, addon, astuces -----------------------------------------
    @app.post("/api/change-password")
    def change_password():
        if (r := need_login()):
            return r
        d = body()
        cur, new = str(d.get("current", "")), str(d.get("new", ""))
        if not check_password_hash(g.user["pw_hash"], cur):
            return err("mot de passe actuel incorrect", 401)
        if len(new) < 10:
            return err("mot de passe : 10 caractères minimum")
        if new == cur:
            return err("le nouveau mot de passe doit être différent")
        db().execute("UPDATE users SET pw_hash=?, must_change_password=0 WHERE id=?",
                     (generate_password_hash(new), g.user["id"]))
        db().commit()
        return jsonify({"ok": True})

    @app.get("/api/addon")
    def addon_info():
        if (r := need_login()):
            return r
        return jsonify({"latest": get_setting("addon_latest_version"), "minimum": get_setting("addon_min_version"),
                        "download_url": get_setting("addon_download_url")})

    @app.get("/api/tips")
    def get_tips():
        if (r := need_login()):
            return r
        rows = db().execute("SELECT id, position, title, body, updated_at FROM tips ORDER BY position, id").fetchall()
        return jsonify({"tips": [dict(x) for x in rows]})

    @app.put("/api/tips")
    def put_tips():
        if not g.user or not g.user["is_admin"]:
            return err("réservé aux admins", 403 if g.user else 401)
        tips = body().get("tips")
        if not isinstance(tips, list) or len(tips) > 50:
            return err("liste d'astuces invalide (50 max)")
        rows = []
        for i, t in enumerate(tips):
            title, text = clean(t.get("title") if isinstance(t, dict) else "", 120), \
                clean(t.get("body") if isinstance(t, dict) else "", 4000)
            if not title:
                return err("chaque astuce a besoin d'un titre")
            rows.append((i, title, text, int(time.time())))
        db().execute("DELETE FROM tips")
        db().executemany("INSERT INTO tips(position, title, body, updated_at) VALUES(?,?,?,?)", rows)
        db().execute("INSERT INTO audit_log(at, admin_user_id, admin_name, action, target, detail) VALUES(?,?,?,?,?,?)",
                     (int(time.time()), g.user["id"], g.user["username"], "tips.update", "tips", f"{len(rows)} astuces"))
        db().commit()
        return jsonify({"ok": True})

    import admin
    admin.register(app, db=db, err=err, init_db=init_db, set_setting=set_setting, get_setting=get_setting, body=body)

    return app


if __name__ == "__main__":
    create_app().run("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8000)
