"""Tests de l'API Flask (nécessite : pip install flask)."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "api"))
try:
    import app as A
except ImportError:  # Flask absent
    A = None

with open(os.path.join(HERE, "fixtures", "export-katet.txt"), encoding="utf-8") as fh:
    TEXT = fh.read()
BANK = "bank: <not_collected: no snapshot stored yet; open the bank once>"


@unittest.skipUnless(A, "Flask non installé")
class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = A.create_app({"DB": os.path.join(self.tmp.name, "t.sqlite"), "TESTING": True,
                                 "SECRET_KEY": "x", "INVITE_CODE": "sesame", "ADMIN_USERNAME": "chef"})
        self.c = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def signup(self, client, name, invite="sesame"):
        return client.post("/api/register", json={"username": name, "password": "motdepasse-long", "invite": invite})

    def imp(self, client, text=TEXT, **kw):
        return client.post("/api/characters/import", data=text.encode(), content_type="text/plain", **kw)

    def test_register_needs_invite_and_valid_input(self):
        self.assertEqual(self.signup(self.c, "alice", "faux").status_code, 403)
        self.assertEqual(self.c.post("/api/register", json={"username": "a", "password": "x", "invite": "sesame"}).status_code, 400)
        self.assertEqual(self.signup(self.c, "alice").status_code, 201)
        self.assertEqual(self.signup(self.app.test_client(), "ALICE").status_code, 409)

    def test_login_logout_me_and_admin(self):
        self.signup(self.c, "chef")
        self.assertTrue(self.c.get("/api/me").get_json()["user"]["is_admin"])
        self.c.post("/api/logout")
        self.assertIsNone(self.c.get("/api/me").get_json()["user"])
        self.assertEqual(self.c.post("/api/login", json={"username": "chef", "password": "non"}).status_code, 401)
        self.assertEqual(self.c.post("/api/login", json={"username": "chef", "password": "motdepasse-long"}).status_code, 200)

    def test_import_requires_login(self):
        self.assertEqual(self.imp(self.c).status_code, 401)

    def test_import_creates_character_and_history(self):
        self.signup(self.c, "alice")
        r = self.imp(self.c)
        self.assertEqual(r.status_code, 201)
        cid = r.get_json()["character_id"]
        d = self.c.get(f"/api/characters/{cid}").get_json()
        self.assertEqual((d["name"], d["class"], d["level"], d["owner"]), ("Katet", "PRIEST", 12, "alice"))
        self.assertEqual(d["history_count"], 1)
        self.assertEqual(len(self.c.get("/api/characters").get_json()["characters"]), 1)

    def test_character_suggestions_are_exposed(self):
        self.signup(self.c, "alice")
        cid = self.imp(self.c).get_json()["character_id"]
        data = self.c.get(f"/api/characters/{cid}").get_json()
        self.assertTrue(any(x["category"] == "talents" for x in data["suggestions"]))
        self.assertEqual(self.app.test_client().get(f"/api/characters/{cid}").status_code, 401)

    def test_same_export_twice_does_not_duplicate_history(self):
        self.signup(self.c, "alice")
        self.imp(self.c)
        r = self.imp(self.c)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["history_added"])
        cid = r.get_json()["character_id"]
        self.assertEqual(len(self.c.get(f"/api/characters/{cid}/history").get_json()["imports"]), 1)

    def test_new_export_updates_and_keeps_history_and_roles(self):
        self.signup(self.c, "alice")
        cid = self.imp(self.c).get_json()["character_id"]
        self.c.put(f"/api/characters/{cid}", json={"roles": {"healer": True, "dps": True}})
        r = self.imp(self.c, TEXT.replace("\nlevel: 12\n", "\nlevel: 13\n"))
        self.assertTrue(r.get_json()["history_added"])
        d = self.c.get(f"/api/characters/{cid}").get_json()
        self.assertEqual(d["level"], 13)
        self.assertEqual(d["roles"], {"tank": False, "dps": True, "healer": True})
        hist = self.c.get(f"/api/characters/{cid}/history").get_json()["imports"]
        self.assertEqual([h["level"] for h in hist], [12, 13])

    def test_not_collected_section_keeps_previous_value(self):
        self.signup(self.c, "alice")
        snap = BANK.replace(BANK, "bank: [stale snapshot captured 2026-11-16 20:02:10 (client local)]\n- Objet (1) x2")
        cid = self.imp(self.c, TEXT.replace(BANK, snap)).get_json()["character_id"]
        self.imp(self.c, TEXT)  # banque « non collectée » cette fois
        bank = self.c.get(f"/api/characters/{cid}").get_json()["parsed"]["bank"]
        self.assertIn("raw_lines", bank)

    def test_other_player_cannot_take_or_edit_character(self):
        self.signup(self.c, "alice")
        cid = self.imp(self.c).get_json()["character_id"]
        other = self.app.test_client()
        self.signup(other, "bob")
        self.assertEqual(self.imp(other).status_code, 403)
        self.assertEqual(other.put(f"/api/characters/{cid}", json={"roles": {"tank": True}}).status_code, 403)
        self.assertEqual(other.delete(f"/api/characters/{cid}").status_code, 403)
        self.assertEqual(other.get(f"/api/characters/{cid}").status_code, 200)  # fiches visibles par tous

    def test_owner_can_delete(self):
        self.signup(self.c, "alice")
        cid = self.imp(self.c).get_json()["character_id"]
        self.assertEqual(self.c.delete(f"/api/characters/{cid}").status_code, 200)
        self.assertEqual(self.c.get(f"/api/characters/{cid}").status_code, 404)

    def test_old_addon_refused_and_garbage_rejected(self):
        self.signup(self.c, "alice")
        old = self.imp(self.c, TEXT.replace("# ForeverCharacterExport 0.3.0", "# ForeverCharacterExport 0.2.0", 1))
        self.assertEqual(old.status_code, 422)
        self.assertEqual(self.imp(self.c, "n'importe quoi").status_code, 400)

    def test_foreign_origin_is_refused(self):
        self.signup(self.c, "alice")
        r = self.imp(self.c, headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    # ---- disponibilités, synthèse, donjon, besoins ------------------------
    def alice_with_char(self):
        self.signup(self.c, "alice")
        cid = self.imp(self.c).get_json()["character_id"]
        return cid

    def test_users_and_availability(self):
        cid = self.alice_with_char()
        self.assertEqual(self.c.put("/api/availability", json={"days": [9]}).status_code, 400)
        self.assertEqual(self.c.put("/api/availability", json={"days": [1, 3], "dungeon_character_id": 999}).status_code, 400)
        self.assertEqual(self.c.put("/api/availability", json={"days": [1, 3], "dungeon_character_id": cid}).status_code, 200)
        me = self.c.get("/api/availability").get_json()
        self.assertEqual((me["days"], me["dungeon_character_id"]), ([1, 3], cid))
        u = self.c.get("/api/users/alice").get_json()
        self.assertEqual(len(u["characters"]), 1)
        self.assertEqual(self.c.get("/api/users/nobody").status_code, 404)
        self.assertEqual(self.c.get("/api/users").get_json()["users"][0]["username"], "alice")

    def test_synthese(self):
        self.alice_with_char()
        s = self.c.get("/api/synthese").get_json()
        self.assertEqual((s["total"], s["by_class"], s["by_player"]), (1, {"PRIEST": 1}, {"alice": 1}))
        self.assertEqual(s["levels"], {"10-19": 1})
        self.assertEqual(self.app.test_client().get("/api/synthese").status_code, 401)

    def test_dungeon_rules(self):
        cid = self.alice_with_char()
        self.c.put("/api/availability", json={"days": [2]})
        self.c.put(f"/api/characters/{cid}", json={"roles": {"healer": True, "dps": True}})
        d = self.c.get("/api/dungeon?day=2").get_json()
        self.assertEqual(len(d["roles"]["healer"]["eligible"]), 1)
        self.assertEqual(d["missing"], {"tank": 1, "dps": 3, "healer": 1})
        self.assertFalse(d["complete"])
        pick = lambda role, **kw: self.c.put("/api/dungeon", json={"day": 2, "role": role, "character_id": cid, **kw})
        self.assertEqual(pick("tank").status_code, 400)       # rôle non coché
        self.assertEqual(self.c.put("/api/dungeon", json={"day": 4, "role": "dps", "character_id": cid}).status_code, 400)  # indisponible
        self.assertEqual(pick("healer").status_code, 200)
        self.assertEqual(pick("dps").status_code, 409)         # une seule place par joueur et par jour
        self.assertEqual(self.c.get("/api/dungeon?day=2").get_json()["missing"]["healer"], 0)
        self.assertEqual(pick("healer", selected=False).status_code, 200)
        self.assertEqual(self.c.get("/api/dungeon?day=9").status_code, 400)

    # ---- admin, réglages, astuces --------------------------------------------
    def admin_and_player(self):
        self.signup(self.c, "chef")  # ADMIN_USERNAME du test
        bob = self.app.test_client()
        self.signup(bob, "bob")
        bob_id = self.c.get("/api/admin/users?q=bob").get_json()["users"][0]["id"]
        return bob, bob_id

    def test_admin_routes_are_server_protected(self):
        self.signup(self.c, "alice")
        for method, url in (("get", "/api/admin/users"), ("get", "/api/admin/settings"), ("get", "/api/admin/audit"),
                            ("get", "/api/admin/backup"), ("post", "/api/admin/reset/needs"),
                            ("post", "/api/admin/invite/regenerate"), ("put", "/api/tips")):
            self.assertEqual(getattr(self.c, method)(url, json={}).status_code, 403, url)
        self.assertEqual(self.app.test_client().get("/api/admin/users").status_code, 401)

    def test_last_admin_cannot_be_removed(self):
        self.signup(self.c, "chef")
        me = self.c.get("/api/me").get_json()["user"]["id"]
        self.assertEqual(self.c.patch(f"/api/admin/users/{me}", json={"is_admin": False}).status_code, 409)
        self.assertEqual(self.c.patch(f"/api/admin/users/{me}", json={"is_active": False}).status_code, 409)
        self.assertEqual(self.c.delete(f"/api/admin/users/{me}").status_code, 409)

    def test_reset_password_forces_change_and_deactivate_blocks_login(self):
        bob, bob_id = self.admin_and_player()
        temp = self.c.post(f"/api/admin/users/{bob_id}/reset-password").get_json()["temporary_password"]
        fresh = self.app.test_client()
        self.assertEqual(fresh.post("/api/login", json={"username": "bob", "password": temp}).status_code, 200)
        self.assertTrue(fresh.get("/api/me").get_json()["user"]["must_change_password"])
        self.assertEqual(fresh.get("/api/characters").status_code, 403)  # bloqué tant que non changé
        self.assertEqual(fresh.post("/api/change-password", json={"current": temp, "new": "nouveau-mot-de-passe"}).status_code, 200)
        self.assertEqual(fresh.get("/api/characters").status_code, 200)
        log = self.c.get("/api/admin/audit").get_json()["entries"]
        self.assertNotIn(temp, str(log))
        self.assertEqual(self.c.patch(f"/api/admin/users/{bob_id}", json={"is_active": False}).status_code, 200)
        self.assertEqual(fresh.get("/api/characters").status_code, 401)  # session invalidée
        self.assertEqual(self.app.test_client().post(
            "/api/login", json={"username": "bob", "password": "nouveau-mot-de-passe"}).status_code, 401)

    def test_delete_user_keeps_or_removes_characters(self):
        bob, bob_id = self.admin_and_player()
        bob.post("/api/characters/import", data=TEXT.encode(), content_type="text/plain")
        self.assertEqual(self.c.delete(f"/api/admin/users/{bob_id}", json={"delete_characters": False}).status_code, 200)
        chars = self.c.get("/api/characters").get_json()["characters"]
        self.assertEqual([x["owner"] for x in chars], ["[orphelin]"])
        self.assertEqual(self.c.delete(f"/api/admin/characters/{chars[0]['id']}").status_code, 200)
        self.assertEqual(self.c.get("/api/characters").get_json()["characters"], [])

    def test_settings_invite_and_registration(self):
        self.signup(self.c, "chef")
        self.assertEqual(self.c.put("/api/admin/settings", json={"addon_min_version": "abc"}).status_code, 400)
        self.assertEqual(self.c.put("/api/admin/settings", json={"invite_code": "x"}).status_code, 400)
        self.assertEqual(self.c.put("/api/admin/settings", json={"addon_download_url": "http://x"}).status_code, 400)
        self.assertEqual(self.c.put("/api/admin/settings", json={"registration_open": "0"}).status_code, 200)
        self.assertEqual(self.signup(self.app.test_client(), "bob").status_code, 403)
        self.c.put("/api/admin/settings", json={"registration_open": "1"})
        code = self.c.post("/api/admin/invite/regenerate").get_json()["invite_code"]
        self.assertEqual(self.signup(self.app.test_client(), "bob").status_code, 403)  # ancien code mort
        self.assertEqual(self.signup(self.app.test_client(), "bob", code).status_code, 201)
        self.c.put("/api/admin/settings", json={"addon_min_version": "0.4.0", "addon_latest_version": "0.4.0"})
        self.assertEqual(self.c.get("/api/addon").get_json()["minimum"], "0.4.0")
        self.assertEqual(self.imp(self.c).status_code, 422)  # l'export 0.3.0 est maintenant trop ancien

    def test_tips_editable_by_admin(self):
        self.signup(self.c, "chef")
        self.assertTrue(self.c.get("/api/tips").get_json()["tips"])
        self.assertEqual(self.c.put("/api/tips", json={"tips": [{"title": "", "body": "x"}]}).status_code, 400)
        self.assertEqual(self.c.put("/api/tips", json={"tips": [{"title": "A <b>", "body": "corps"}]}).status_code, 200)
        self.assertEqual(self.c.get("/api/tips").get_json()["tips"][0]["title"], "A &lt;b&gt;")

    def test_reset_needs_requires_word_and_makes_backup(self):
        self.signup(self.c, "chef")
        cid = self.imp(self.c).get_json()["character_id"]
        self.c.post("/api/needs", json={"item_name": "Lin", "quantity": 1, "character_id": cid})
        self.assertEqual(self.c.post("/api/admin/reset/needs", json={"confirm": "oui"}).status_code, 400)
        self.assertEqual(len(self.c.get("/api/needs").get_json()["needs"]), 1)
        r = self.c.post("/api/admin/reset/needs", json={"confirm": "RESET"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.get("/api/needs").get_json()["needs"], [])
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "backups", r.get_json()["backup"])))
        self.assertEqual(self.c.get("/api/characters").get_json()["characters"][0]["name"], "Katet")  # fiche intacte
        self.assertEqual(self.c.post("/api/admin/reset/inconnu", json={"confirm": "RESET"}).status_code, 404)

    def test_history_purge_and_backup_restore_roundtrip(self):
        self.signup(self.c, "chef")
        cid = self.imp(self.c).get_json()["character_id"]
        data = self.c.get("/api/admin/backup").data
        self.assertTrue(data.startswith(b"SQLite format 3"))
        self.assertEqual(self.c.delete(f"/api/admin/history/{cid}").get_json()["deleted"], 1)
        self.assertEqual(self.c.get(f"/api/characters/{cid}/history").get_json()["imports"], [])
        self.assertEqual(self.c.post("/api/admin/restore", data=b"pas une base").status_code, 400)
        self.assertEqual(self.c.post("/api/admin/restore", data=data).status_code, 200)
        self.assertEqual(len(self.c.get(f"/api/characters/{cid}/history").get_json()["imports"]), 1)

    def test_needs_flow(self):
        cid = self.alice_with_char()
        bob = self.app.test_client()
        self.signup(bob, "bob")
        bob_cid = self.imp(bob, TEXT.replace("Katet", "Bobette")).get_json()["character_id"]
        self.assertEqual(self.c.post("/api/needs", json={"item_name": "", "quantity": 1, "character_id": cid}).status_code, 400)
        self.assertEqual(self.c.post("/api/needs", json={"item_name": "Lin", "quantity": 0, "character_id": cid}).status_code, 400)
        self.assertEqual(self.c.post("/api/needs", json={"item_name": "Lin", "quantity": 1, "character_id": bob_cid}).status_code, 400)
        r = self.c.post("/api/needs", json={"item_name": "<b>Lin</b>", "quantity": 5, "character_id": cid, "profession": "Couture"})
        self.assertEqual(r.status_code, 201)
        nid = r.get_json()["id"]
        needs = self.c.get("/api/needs?status=open&profession=couture").get_json()["needs"]
        self.assertEqual((len(needs), needs[0]["item_name"]), (1, "&lt;b&gt;Lin&lt;/b&gt;"))  # échappé
        self.assertEqual(self.c.post(f"/api/needs/{nid}/offer", json={"character_id": cid}).status_code, 400)  # son propre besoin
        self.assertEqual(bob.post(f"/api/needs/{nid}/offer", json={"character_id": cid}).status_code, 400)     # perso d'autrui
        self.assertEqual(bob.post(f"/api/needs/{nid}/offer", json={"character_id": bob_cid}).status_code, 201)
        self.assertEqual(self.c.get("/api/needs").get_json()["needs"][0]["offers"][0]["username"], "bob")
        self.assertEqual(bob.patch(f"/api/needs/{nid}/status", json={"status": "filled"}).status_code, 403)
        self.assertEqual(bob.delete(f"/api/needs/{nid}").status_code, 403)
        self.assertEqual(self.c.patch(f"/api/needs/{nid}/status", json={"status": "filled"}).status_code, 200)
        self.assertEqual(self.c.get("/api/needs?status=open").get_json()["needs"], [])
        self.assertEqual(self.c.put(f"/api/needs/{nid}", json={"quantity": 7}).status_code, 200)
        self.assertEqual(self.c.delete(f"/api/needs/{nid}").status_code, 200)


if __name__ == "__main__":
    unittest.main()
