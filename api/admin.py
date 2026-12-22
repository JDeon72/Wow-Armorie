"""Routes /api/admin/* : comptes, réglages, modération, sauvegardes, réinitialisations, audit.

Chaque route vérifie is_admin côté serveur et écrit dans audit_log. Un mot de passe temporaire
n'est jamais journalisé (il n'apparaît que dans la réponse à la réinitialisation).
"""
import io
import os
import re
import secrets
import sqlite3
import tempfile
import time
from functools import wraps

from flask import g, jsonify, request, send_file
from werkzeug.security import generate_password_hash

import parser as P

MAX_BACKUP_KEEP = 10
MAX_RESTORE_BYTES = 100_000_000
CONFIRM_WORD = "RESET"
ORPHAN_NAME = "[orphelin]"
SQLITE_MAGIC = b"SQLite format 3\x00"
SETTING_KEYS = ("registration_open", "max_import", "login_max_user", "login_max_ip",
                "addon_latest_version", "addon_min_version", "addon_download_url")


def register(app, *, db, err, init_db, set_setting, get_setting, body):
    def admin_required(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if not g.user:
                return err("connexion requise", 401)
            if not g.user["is_admin"]:
                return err("réservé aux admins", 403)
            return fn(*a, **kw)
        return wrapper

    def audit(action, target="", detail=""):
        db().execute("INSERT INTO audit_log(at, admin_user_id, admin_name, action, target, detail) VALUES(?,?,?,?,?,?)",
                     (int(time.time()), g.user["id"], g.user["username"], action, str(target)[:200], str(detail)[:500]))

    def backup_dir():
        d = os.path.join(os.path.dirname(os.path.abspath(app.config["DB"])), "backups")
        os.makedirs(d, exist_ok=True)
        return d

    def make_backup():
        """Copie cohérente de la base dans backups/AAAA-MM-JJ_HHMM.sqlite, rotation des 10 dernières."""
        d = backup_dir()
        name = time.strftime("%Y-%m-%d_%H%M")
        path = os.path.join(d, name + ".sqlite")
        if os.path.exists(path):
            path = os.path.join(d, name + time.strftime("%S") + ".sqlite")
        dest = sqlite3.connect(path)
        try:
            db().commit()
            db().backup(dest)
        finally:
            dest.close()
        files = sorted((f for f in os.listdir(d) if f.endswith(".sqlite")),
                       key=lambda f: os.path.getmtime(os.path.join(d, f)))
        for old in files[:-MAX_BACKUP_KEEP]:
            os.remove(os.path.join(d, old))
        return os.path.basename(path)

    def active_admins():
        return db().execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1").fetchone()[0]

    def get_user(uid):
        return db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    # ---- comptes ---------------------------------------------------------------
    @app.get("/api/admin/users")
    @admin_required
    def admin_users():
        q = "%" + request.args.get("q", "").strip().replace("%", "").replace("_", "") + "%"
        rows = db().execute("SELECT u.id, u.username, u.created_at, u.last_login_at, u.is_admin, u.is_active, "
                            "u.must_change_password, (SELECT COUNT(*) FROM characters c WHERE c.user_id=u.id) AS n_chars "
                            "FROM users u WHERE u.username LIKE ? ORDER BY u.username COLLATE NOCASE", (q,)).fetchall()
        return jsonify({"users": [dict(x) for x in rows]})

    @app.post("/api/admin/users/<int:uid>/reset-password")
    @admin_required
    def admin_reset_password(uid):
        u = get_user(uid)
        if not u:
            return err("joueur introuvable", 404)
        temp = secrets.token_urlsafe(9)
        db().execute("UPDATE users SET pw_hash=?, must_change_password=1 WHERE id=?",
                     (generate_password_hash(temp), uid))
        audit("user.reset_password", u["username"])  # jamais le mot de passe
        db().commit()
        return jsonify({"temporary_password": temp})

    @app.patch("/api/admin/users/<int:uid>")
    @admin_required
    def admin_patch_user(uid):
        u = get_user(uid)
        if not u:
            return err("joueur introuvable", 404)
        d = body()
        changes = {}
        for key in ("is_active", "is_admin"):
            if key in d:
                if not isinstance(d[key], bool):
                    return err(f"{key} : booléen attendu")
                changes[key] = int(d[key])
        if not changes:
            return err("rien à modifier")
        loses_admin = u["is_admin"] and u["is_active"] and (changes.get("is_admin") == 0 or changes.get("is_active") == 0)
        if loses_admin and active_admins() <= 1:
            return err("impossible de retirer le dernier admin", 409)
        db().execute("UPDATE users SET " + ", ".join(f"{k}=?" for k in changes) + " WHERE id=?",
                     (*changes.values(), uid))
        audit("user.update", u["username"], ", ".join(f"{k}={v}" for k, v in changes.items()))
        db().commit()
        return jsonify({"ok": True})

    def orphan_id():
        r = db().execute("SELECT id FROM users WHERE username=?", (ORPHAN_NAME,)).fetchone()
        if r:
            return r["id"]
        return db().execute("INSERT INTO users(username, pw_hash, created_at, is_active) VALUES(?,?,?,0)",
                            (ORPHAN_NAME, generate_password_hash(secrets.token_hex(32)), int(time.time()))).lastrowid

    @app.delete("/api/admin/users/<int:uid>")
    @admin_required
    def admin_delete_user(uid):
        u = get_user(uid)
        if not u:
            return err("joueur introuvable", 404)
        if u["username"] == ORPHAN_NAME:
            return err("le compte orphelin ne se supprime pas")
        if u["is_admin"] and u["is_active"] and active_admins() <= 1:
            return err("impossible de supprimer le dernier admin", 409)
        delete_chars = bool(body().get("delete_characters", False))
        if delete_chars:
            db().execute("DELETE FROM characters WHERE user_id=?", (uid,))
        else:
            db().execute("UPDATE characters SET user_id=? WHERE user_id=?", (orphan_id(), uid))
        db().execute("DELETE FROM users WHERE id=?", (uid,))  # besoins, offres, places, dispos : en cascade
        audit("user.delete", u["username"], "personnages supprimés" if delete_chars else "personnages conservés (orphelin)")
        db().commit()
        return jsonify({"ok": True})

    # ---- réglages ---------------------------------------------------------------
    def validate_setting(key, value):
        value = str(value).strip()
        if key == "registration_open":
            return value if value in ("0", "1") else None
        if key == "max_import":
            return value if value.isdigit() and 1000 <= int(value) <= 500_000 else None
        if key in ("login_max_user", "login_max_ip"):
            return value if value.isdigit() and 1 <= int(value) <= 1000 else None
        if key in ("addon_latest_version", "addon_min_version"):
            return value if P.version_key(value) is not None else None
        if key == "addon_download_url":
            return value if re.match(r"^https://[^\s<>\"']{3,300}$", value) else None
        return None

    @app.get("/api/admin/settings")
    @admin_required
    def admin_get_settings():
        keys = ("invite_code",) + SETTING_KEYS
        return jsonify({k: get_setting(k) for k in keys})

    @app.put("/api/admin/settings")
    @admin_required
    def admin_put_settings():
        d = body()
        if not d or any(k not in SETTING_KEYS for k in d):
            return err("réglage inconnu")
        clean_values = {}
        for k, v in d.items():
            cv = validate_setting(k, v)
            if cv is None:
                return err(f"valeur invalide pour {k}")
            clean_values[k] = cv
        for k, v in clean_values.items():
            set_setting(k, v)
        audit("settings.update", ",".join(clean_values), "; ".join(f"{k}={v}" for k, v in clean_values.items()))
        db().commit()
        return jsonify({"ok": True})

    @app.post("/api/admin/invite/regenerate")
    @admin_required
    def admin_regenerate_invite():
        code = secrets.token_urlsafe(9)
        set_setting("invite_code", code)
        audit("invite.regenerate", "invite_code")  # le code lui-même n'est pas journalisé
        db().commit()
        return jsonify({"invite_code": code})

    # ---- modération ---------------------------------------------------------------
    @app.delete("/api/admin/characters/<int:cid>")
    @admin_required
    def admin_delete_character(cid):
        c = db().execute("SELECT name FROM characters WHERE id=?", (cid,)).fetchone()
        if not c:
            return err("personnage introuvable", 404)
        db().execute("DELETE FROM characters WHERE id=?", (cid,))
        audit("character.delete", c["name"])
        db().commit()
        return jsonify({"ok": True})

    @app.delete("/api/admin/history/<int:cid>")
    @admin_required
    def admin_purge_history(cid):
        c = db().execute("SELECT name FROM characters WHERE id=?", (cid,)).fetchone()
        if not c:
            return err("personnage introuvable", 404)
        before = request.args.get("before")  # timestamp : purge par ancienneté ; sinon tout
        if before is not None:
            if not before.isdigit():
                return err("paramètre before invalide")
            n = db().execute("DELETE FROM character_imports WHERE character_id=? AND imported_at<?",
                             (cid, int(before))).rowcount
        else:
            n = db().execute("DELETE FROM character_imports WHERE character_id=?", (cid,)).rowcount
        audit("history.purge", c["name"], f"{n} imports supprimés")
        db().commit()
        return jsonify({"deleted": n})

    @app.delete("/api/admin/needs/<int:nid>/offers/<int:uid>")
    @admin_required
    def admin_delete_offer(nid, uid):
        n = db().execute("DELETE FROM need_offers WHERE need_id=? AND user_id=?", (nid, uid)).rowcount
        audit("offer.delete", f"besoin {nid}", f"joueur {uid}")
        db().commit()
        return jsonify({"deleted": n})

    # ---- zone dangereuse -------------------------------------------------------------
    def reset_needs():
        db().execute("DELETE FROM need_offers")
        db().execute("DELETE FROM needs")

    def reset_dungeon():
        db().execute("DELETE FROM dungeon_slots")
        db().execute("DELETE FROM availability")

    def reset_history():
        db().execute("DELETE FROM character_imports")

    def reset_characters():
        reset_needs()
        db().execute("DELETE FROM dungeon_slots")
        db().execute("UPDATE users SET dungeon_character_id=NULL")
        db().execute("DELETE FROM characters")  # imports en cascade

    def reset_database():
        reset_characters()
        reset_dungeon()
        if body().get("include_admins") is True:
            db().execute("DELETE FROM users")
        else:
            db().execute("DELETE FROM users WHERE is_admin=0")
        db().execute("DELETE FROM tips")

    SCOPES = {"needs": reset_needs, "dungeon": reset_dungeon, "history": reset_history,
              "characters": reset_characters, "database": reset_database}

    @app.post("/api/admin/reset/<scope>")
    @admin_required
    def admin_reset(scope):
        if scope not in SCOPES:
            return err("portée inconnue", 404)
        if body().get("confirm") != CONFIRM_WORD:
            return err(f"confirmation requise : saisir {CONFIRM_WORD}")
        saved = make_backup()
        SCOPES[scope]()
        audit("reset." + scope, scope, f"sauvegarde {saved}")
        db().commit()
        if scope == "database":
            init_db()  # réensemence réglages et astuces
        return jsonify({"ok": True, "backup": saved})

    # ---- sauvegarde et restauration -----------------------------------------------------
    @app.get("/api/admin/backup")
    @admin_required
    def admin_backup():
        fd, path = tempfile.mkstemp(suffix=".sqlite")
        os.close(fd)
        try:
            dest = sqlite3.connect(path)
            try:
                db().backup(dest)
            finally:
                dest.close()
            with open(path, "rb") as fh:
                data = fh.read()
        finally:
            os.remove(path)
        audit("backup.download", "base")
        db().commit()
        return send_file(io.BytesIO(data), mimetype="application/x-sqlite3", as_attachment=True,
                         download_name=time.strftime("armurerie_%Y-%m-%d_%H%M.sqlite"))

    @app.post("/api/admin/restore")
    @admin_required
    def admin_restore():
        request.max_content_length = MAX_RESTORE_BYTES
        data = request.get_data()
        if not data.startswith(SQLITE_MAGIC):
            return err("ce fichier n'est pas une base SQLite")
        fd, path = tempfile.mkstemp(suffix=".sqlite")
        os.close(fd)
        try:
            with open(path, "wb") as fh:
                fh.write(data)
            src = sqlite3.connect(path)
            try:
                ok = src.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not ok or not {"users", "characters"} <= tables:
                    return err("base invalide (intégrité ou tables manquantes)")
                admins = src.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1").fetchone()[0]
                if admins < 1:
                    return err("la base à restaurer ne contient aucun admin actif : refusé", 409)
                saved = make_backup()
                admin_name, admin_id = g.user["username"], g.user["id"]
                db().commit()
                src.backup(db())
            finally:
                src.close()
        finally:
            os.remove(path)
        init_db()  # migrations d'une base plus ancienne
        db().execute("INSERT INTO audit_log(at, admin_user_id, admin_name, action, target, detail) VALUES(?,?,?,?,?,?)",
                     (int(time.time()), admin_id, admin_name, "backup.restore", "base", f"sauvegarde avant : {saved}"))
        db().commit()
        return jsonify({"ok": True, "backup": saved})

    # ---- journal d'audit -----------------------------------------------------------------
    @app.get("/api/admin/audit")
    @admin_required
    def admin_audit():
        try:
            limit = min(500, max(1, int(request.args.get("limit", 100))))
        except ValueError:
            return err("limit invalide")
        rows = db().execute("SELECT id, at, admin_user_id, admin_name, action, target, detail FROM audit_log "
                            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return jsonify({"entries": [dict(x) for x in rows]})
