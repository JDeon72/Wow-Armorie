"""Tests du parseur. Lancer depuis la racine du projet :
    python -m unittest discover -s tests -v
(bibliothèque standard uniquement, aucun paquet à installer)."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "api"))

import parser as P  # noqa: E402

FIXTURE = os.path.join(HERE, "fixtures", "export-katet.txt")
with open(FIXTURE, encoding="utf-8") as fh:
    TEXT = fh.read()
R = P.parse_export(TEXT)


class Header(unittest.TestCase):
    def test_meta(self):
        m = R["meta"]
        self.assertEqual(m["addon_version"], "0.3.0")
        self.assertEqual(m["game_version"], "1.60.1")
        self.assertEqual(m["build"], 70938)
        self.assertEqual(m["interface"], 16001)
        self.assertEqual(m["captured"], "2026-11-17 06:59:37")
        self.assertEqual(m["captured_epoch"], 1794895177)
        self.assertFalse(m["runtime_verified"])
        self.assertTrue(m["complete"])

    def test_no_warning_on_reference_export(self):
        self.assertEqual(R["warnings"], [])
        self.assertEqual(R["missing_sections"], [])
        self.assertEqual(R["unknown_sections"], {})


class Character(unittest.TestCase):
    def test_identity(self):
        i = R["character"]["identity"]
        self.assertEqual(i["name"], "Katet")
        self.assertEqual(i["realm"], "CAMWOW EU4 Realm 5 PvE")
        self.assertEqual(i["realm_normalized"], "CAMWOWEU4Realm5PvE")
        self.assertEqual(i["class"], {"name": "Prêtresse", "token": "PRIEST", "id": 5})
        self.assertEqual(i["race"], {"name": "Gnome", "token": "Gnome", "id": 7})
        self.assertEqual(i["faction"], "Alliance")
        self.assertEqual(i["level"], 12)
        self.assertEqual(i["locale"], "frFR")
        self.assertEqual(P.character_key(R), ("Katet", "CAMWOWEU4Realm5PvE"))

    def test_xp_money_played(self):
        c = R["character"]
        self.assertEqual(c["xp"], {"current": 1192, "max": 10100, "pct": 11.8})
        self.assertEqual(c["rested_xp"]["amount"], 606)
        self.assertEqual(c["money_copper"], 717)
        self.assertEqual(c["played"]["total"]["seconds"], 37652)
        self.assertEqual(c["played"]["total"]["state"], "live")
        self.assertEqual(c["played"]["level"]["seconds"], 757)

    def test_restricted_values_are_not_numbers(self):
        v = R["character"]["vitals"]
        self.assertEqual(P.missing_status(v["health"]), "restricted")
        self.assertEqual(v["health"]["api"], "UnitHealth")
        self.assertEqual(v["health_max"], 267)
        self.assertEqual(v["power_type"], {"id": 0, "token": "MANA"})
        self.assertEqual(v["power_max"], 629)

    def test_guild_empty_is_a_real_empty(self):
        g = R["character"]["guild"]
        self.assertIs(g["in_guild"], False)
        self.assertEqual(P.missing_status(g["name"]), "empty")

    def test_primary_stats(self):
        s = R["character"]["primary_stats"]
        self.assertEqual(s["strength"]["effective"], 17)
        self.assertEqual(s["stamina"]["posBuff"], 6)
        self.assertEqual(s["intellect"], {"effective": 43, "base": 43, "posBuff": 5, "negBuff": 0})

    def test_generic_fields(self):
        f = R["character"]["fields"]
        self.assertEqual(f["crit spell"], 5.31)
        self.assertEqual(f["dodge"], 5.06)
        self.assertEqual(f["armor"]["effective"], 144)
        self.assertEqual(f["map position"], {"x": 47.32, "y": 52.21})
        self.assertIsNone(f["attack speed"]["offhand"])
        self.assertEqual(f["attack speed"]["mainhand"], 2.1)


class Equipment(unittest.TestCase):
    def slot(self, name):
        return next(s for s in R["equipment"]["slots"] if s["slot_name"] == name)

    def test_counts_match_export_summary(self):
        c, e = R["equipment"]["computed"], R["equipment"]["export_summary"]
        self.assertEqual((c["equipped"], c["total_slots"], c["empty"]), (11, 19, 8))
        self.assertEqual((e["equipped"], e["total"], e["empty"]), (11, 19, 8))

    def test_ammo_is_not_gear(self):
        ammo = self.slot("AmmoSlot")
        self.assertEqual(P.missing_status(ammo["item"]), "not_collected")
        self.assertEqual(ammo["count"], 1)

    def test_item_details(self):
        chest = self.slot("ChestSlot")
        self.assertEqual(chest["item"], {"id": 6241, "name": "Robe blanche en lin"})
        self.assertEqual(chest["quality"], 2)
        self.assertEqual(chest["quality_name"], "Uncommon")
        self.assertEqual(chest["ilvl"], 10)
        self.assertEqual(chest["durability"], {"current": 32, "max": 45, "pct": 71})
        self.assertEqual(chest["inv_type"], "INVTYPE_ROBE")
        self.assertEqual(chest["type_text"], "Armure/Tissu")

    def test_apostrophe_name_and_no_durability(self):
        ring = self.slot("Finger0Slot")
        self.assertEqual(ring["item"]["name"], "Manchettes d’Avala")
        self.assertIsNone(ring["durability"])

    def test_empty_slots(self):
        self.assertTrue(self.slot("HeadSlot")["empty"])
        self.assertEqual(R["equipment"]["computed"]["empty_slot_names"],
                         ["HeadSlot", "NeckSlot", "ShoulderSlot", "TabardSlot", "Finger1Slot",
                          "Trinket0Slot", "Trinket1Slot", "SecondaryHandSlot"])

    def test_computed_values(self):
        c = R["equipment"]["computed"]
        self.assertEqual(c["avg_ilvl"], 10.2)
        self.assertEqual(c["lowest_durability_pct"], 44)
        self.assertEqual(c["lowest_durability_slot"], "FeetSlot")
        self.assertEqual(c["broken"], 0)
        # le pourcentage recalculé (arrondi vers le bas) reproduit celui de l'export
        self.assertEqual(self.slot("HandsSlot")["durability"]["pct"], 87)


class Bags(unittest.TestCase):
    def test_slots_and_totals(self):
        b = R["bags"]
        self.assertEqual(b["slots"], {"free": 29, "total": 50, "used": 21})
        self.assertEqual(len(b["items"]), 19)
        snapper = next(i for i in b["items"] if i["id"] == 4592)
        self.assertEqual(snapper["count"], 49)

    def test_bag_details(self):
        bags = {x["id"]: x for x in R["bags"]["bags"]}
        self.assertEqual(sorted(bags), [-1, 0, 1, 2, 3, 4, 5])
        self.assertEqual(bags[0]["size"], 20)
        self.assertIsNone(bags[0]["bag_item"])
        self.assertEqual(bags[1]["bag_item"], {"id": 277977, "name": "Sac à loquet en canevas"})
        self.assertEqual(bags[0]["empty_slots"], [2, 3, 4, 5, 6] + list(range(8, 21)))
        self.assertEqual(bags[5]["token"], "ReagentBag")
        self.assertEqual(bags[-1]["free"], 32)
        self.assertEqual(sum(b["free"] for k, b in bags.items() if k != -1), 29)

    def test_stack_sum_matches_aggregate(self):
        total = sum(s["count"] for b in R["bags"]["bags"] if b["id"] != -1
                    for s in b["stacks"] if s["id"] == 4592)
        self.assertEqual(total, 49)


class Bank(unittest.TestCase):
    def test_not_collected_is_not_empty(self):
        self.assertEqual(P.missing_status(R["bank"]), "not_collected")


class Quests(unittest.TestCase):
    def test_log(self):
        q = R["quests"]
        self.assertEqual(q["slots"], {"used": 7, "max": 40, "log_entries": 12})
        self.assertEqual([z["zone"] for z in q["log"]],
                         ["Dun Morogh", "Forgefer", "La salle des Thanes", "Loch Modan", "Campement"])
        quests = {x["id"]: x for z in q["log"] for x in z["quests"]}
        self.assertEqual(len(quests), 7)
        self.assertTrue(quests[291]["ready_to_turn_in"])
        self.assertFalse(quests[416]["complete"])
        self.assertEqual(quests[416]["objectives"][0]["max"], 12)
        self.assertEqual(quests[224]["objectives"][1]["text"],
                         "Eclaireur Brisepierre : 0/10 /4personnage tué:personnages tués;")
        self.assertEqual(P.missing_status(quests[1339]["objectives"]), "empty")

    def test_completed_ids(self):
        q = R["quests"]
        self.assertEqual(q["completed_declared"], 112)
        self.assertEqual(len(q["completed_ids"]), 112)
        self.assertEqual(len(set(q["completed_ids"])), 112)
        self.assertEqual(q["completed_ids"][0], 170)
        self.assertEqual(q["completed_ids"][-1], 99582)
        self.assertEqual(q["completed_ids"], sorted(q["completed_ids"]))

    def test_truncated_id_list_warns(self):
        cut = TEXT.replace("98319,98321,98322,98323,98326,98574,99158,99159,99160,99161,99162,99582", "98319")
        r = P.parse_export(cut)
        self.assertTrue(any("quêtes terminées annoncées" in w for w in r["warnings"]))


class Talents(unittest.TestCase):
    def test_points_and_purchased(self):
        t = R["talents"]
        self.assertEqual(t["points"], {"spent": 2, "available": 1})
        self.assertEqual(t["config"]["id"], 6780444)
        self.assertEqual(t["config"]["trees"], [1114])
        self.assertEqual(t["trees"][0]["nodes"], 53)
        self.assertEqual(t["purchased"], [{"node_id": 105850, "rank": 2, "max_rank": 2,
                                           "name": "Spécialisation Baguette", "spell_id": 14524,
                                           "entry_id": 130579}])


class Spells(unittest.TestCase):
    def test_counts(self):
        s = R["spells"]
        self.assertEqual(s["total"], 23)
        self.assertEqual([len(g["spells"]) for g in s["groups"]], [9, 7, 4, 3])
        self.assertEqual([g["skill_line"] for g in s["groups"]], [1, 2, 3, 4])

    def test_ranks_and_flags(self):
        spells = {x["id"]: x for g in R["spells"]["groups"] for x in g["spells"]}
        self.assertEqual((spells[591]["name"], spells[591]["rank"]), ("Châtiment", 2))
        self.assertEqual(spells[2053]["rank"], 3)
        self.assertTrue(spells[81]["passive"])
        self.assertEqual(spells[20589]["tags"], ["Raciale"])
        self.assertIsNone(spells[5019]["rank"])

    def test_name_with_parentheses(self):
        spells = {x["id"]: x for g in R["spells"]["groups"] for x in g["spells"]}
        eng = spells[20593]
        self.assertEqual(eng["name"], "Spécialisation (Ingénierie)")
        self.assertTrue(eng["passive"])
        self.assertEqual(eng["tags"], ["Raciale passive"])
        self.assertEqual(spells[1259823]["name"], "Eurêka !")


class Skills(unittest.TestCase):
    def test_professions_deduplicated(self):
        prof = {s["name"]: (s["rank"], s["max"]) for s in R["skills"]["professions"]}
        self.assertEqual(prof, {"Couture": (44, 75), "Enchantement": (20, 75)})

    def test_secondary(self):
        sec = {s["name"]: (s["rank"], s["max"]) for s in R["skills"]["secondary"]}
        self.assertEqual(sec, {"Cuisine": (111, 150), "Pêche": (110, 150), "Secourisme": (1, 75)})

    def test_weapons_and_languages(self):
        self.assertEqual({s["name"] for s in R["skills"]["weapons"]},
                         {"Baguettes", "Défense", "Mains nues", "Masse"})
        self.assertEqual(len(R["skills"]["languages"]), 2)


class Reputation(unittest.TestCase):
    def test_factions(self):
        g = R["reputation"]["groups"][0]
        self.assertEqual((g["name"], g["id"]), ("Alliance", 469))
        self.assertEqual(len(g["factions"]), 4)
        gnome = next(f for f in g["factions"] if f["id"] == 54)
        self.assertEqual((gnome["progress"], gnome["progress_max"]), (4578, 6000))
        self.assertEqual(gnome["standing_label"], "Amicale")
        self.assertEqual(gnome["range"], [3000, 9000])
        self.assertIs(gnome["atWar"], False)
        self.assertIs(gnome["active"], True)
        self.assertEqual(P.missing_status(R["reputation"]["meta"]["watched"]), "empty")


class Others(unittest.TestCase):
    def test_currency_and_honor(self):
        c = R["currency"]
        self.assertEqual(P.missing_status(c["_"]["currency list"]), "empty")
        self.assertEqual(c["PvP / honor (stat APIs, not entries of the currency list)"]["honor max"], 5500)

    def test_pet(self):
        self.assertIs(R["pet"]["Pet unit"]["UnitExists('pet')"], False)
        stable = R["pet"]["Stable (C_StableInfo; slot 1 = current pet, slots 2.. = stable slots)"]
        self.assertEqual(P.missing_status(stable["slot 1 (current pet slot)"]), "not_collected")

    def test_auras(self):
        a = R["auras"]
        self.assertEqual(len(a["buffs"]), 2)
        self.assertEqual(a["buffs"][0]["remaining_seconds"], 21 * 60 + 4)
        self.assertEqual(a["buffs"][0]["total_seconds"], 3600)
        self.assertEqual(P.missing_status(a["debuffs"]), "empty")
        self.assertEqual(P.missing_status(a["pet_auras"]), "empty")

    def test_flightpaths_are_stale(self):
        f = R["flightpaths"]
        self.assertTrue(f["stale"])
        self.assertEqual(f["captured"], "2026-11-16 20:02:10")
        pts = f["zones"][0]["points"]
        self.assertEqual(len(pts), 18)
        self.assertEqual([p["name"] for p in pts if p["state"] == "current"], ["Thelsamar, Loch Modan"])

    def test_actionbars(self):
        a = R["actionbars"]
        self.assertEqual(len(a["slots"]), 13)
        self.assertEqual(a["slots"][0], {"slot": 1, "kind": "spell", "name": "Tir",
                                         "id_kind": "spellID", "id": 5019})
        self.assertEqual(a["slots"][10]["kind"], "item")

    def test_addons(self):
        names = {a["name"]: a["version"] for a in R["addons"]["running"]}
        self.assertEqual(names["ForeverCharacterExport"], "v0.3.0")
        self.assertEqual(names["ArmoryForgeExport"], "v0.2.0-beta")
        self.assertEqual(len(names), 4)

    def test_coverage(self):
        c = R["coverage"]["sections"]
        self.assertEqual(c["character"], {"ok": 66, "empty": 1, "not_collected": 0,
                                          "unsupported": 0, "restricted": 2, "error": 0})
        self.assertEqual(len(c), 15)
        self.assertTrue(R["coverage"]["unread"])

    def test_sections_meta(self):
        self.assertEqual(R["sections_meta"]["character"], {"ok": 66, "empty": 1, "not_read": 2})


class Summary(unittest.TestCase):
    def test_summary(self):
        s = P.summarize(R)
        self.assertEqual(s["name"], "Katet")
        self.assertEqual(s["class_token"], "PRIEST")
        self.assertEqual(s["level"], 12)
        self.assertEqual(s["played_seconds"], 37652)
        self.assertEqual(s["money_copper"], 717)
        self.assertEqual(s["avg_ilvl"], 10.2)
        self.assertEqual(s["addon_version"], "0.3.0")
        self.assertTrue(s["complete"])

    def test_result_is_json_serialisable(self):
        json.dumps(R, ensure_ascii=False)


class Robustness(unittest.TestCase):
    def test_empty_and_garbage(self):
        for bad in ("", "   \n", "bonjour", "## foo\nbar: 1"):
            with self.assertRaises(P.ExportError):
                P.parse_export(bad)

    def test_truncated_paste(self):
        cut = TEXT[: TEXT.index("## bags")]
        r = P.parse_export(cut)
        self.assertFalse(r["meta"]["complete"])
        self.assertTrue(any("# end" in w for w in r["warnings"]))
        self.assertIn("bags", r["missing_sections"])
        self.assertEqual(r["character"]["identity"]["name"], "Katet")
        self.assertNotIn("bags", r)

    def test_crlf_and_bom(self):
        r = P.parse_export("\ufeff" + TEXT.replace("\n", "\r\n"))
        self.assertEqual(P.summarize(r), P.summarize(R))
        self.assertEqual(r["bags"]["slots"], R["bags"]["slots"])

    def test_unknown_section_is_kept_aside(self):
        r = P.parse_export(TEXT.replace("## coverage", "## futur\nclé: valeur\n\n## coverage"))
        self.assertEqual(r["unknown_sections"], {"futur": ["clé: valeur", ""]})
        self.assertTrue(any("futur" in w for w in r["warnings"]))
        self.assertEqual(r["character"]["identity"]["name"], "Katet")

    def test_unknown_lines_warn_but_do_not_fail(self):
        r = P.parse_export(TEXT.replace("armor penetration: 0", "armor penetration: 0\nligne bizarre sans séparateur"))
        self.assertTrue(any("ligne non reconnue" in w for w in r["warnings"]))

    def test_section_error_is_isolated(self):
        original = P._PARSERS["talents"]
        P._PARSERS["talents"] = lambda lines, ctx: 1 / 0
        try:
            r = P.parse_export(TEXT)
        finally:
            P._PARSERS["talents"] = original
        self.assertEqual(r["talents"]["error"], "ZeroDivisionError")
        self.assertTrue(any("[talents]" in w for w in r["warnings"]))
        self.assertEqual(r["character"]["identity"]["name"], "Katet")

    def test_other_locale_tokens_drive_logic(self):
        en = TEXT.replace("class: Prêtresse (token PRIEST, id 5)", "class: Priest (token PRIEST, id 5)")
        r = P.parse_export(en)
        self.assertEqual(P.summarize(r)["class_token"], "PRIEST")

    def test_missing_version_header_is_tolerated(self):
        no_head = "\n".join(TEXT.splitlines()[1:])
        r = P.parse_export(no_head)
        self.assertIsNone(r["meta"]["addon_version"])
        self.assertTrue(any("Version de l'addon illisible" in w for w in r["warnings"]))


class Versions(unittest.TestCase):
    def test_numeric_comparison(self):
        self.assertEqual(P.compare_versions("0.10.0", "0.9.0"), 1)  # pas une comparaison de chaînes
        self.assertEqual(P.compare_versions("0.3.0", "0.3.0"), 0)
        self.assertEqual(P.compare_versions("v0.2.9", "0.3.0"), -1)
        self.assertEqual(P.compare_versions("0.3", "0.3.0"), 0)
        self.assertEqual(P.compare_versions("0.2.0-beta", "0.2.0"), -1)
        self.assertIsNone(P.compare_versions("n'importe quoi", "0.3.0"))

    def test_check(self):
        chk = P.check_addon_version
        self.assertEqual(chk("0.3.0", "0.3.0", "0.3.0")["status"], "ok")
        self.assertEqual(chk("0.4.0", "0.3.0", "0.3.0")["status"], "newer")
        self.assertEqual(chk("0.3.1", "0.4.0", "0.3.0")["status"], "outdated")
        self.assertEqual(chk("0.2.0", "0.4.0", "0.3.0")["status"], "too_old")
        self.assertEqual(chk(None, "0.3.0", "0.3.0")["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
