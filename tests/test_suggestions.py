"""Tests des suggestions calculées depuis l'export."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "api"))

import parser as P
import suggestions as S

with open(os.path.join(HERE, "fixtures", "export-katet.txt"), encoding="utf-8") as fh:
    KATET = P.parse_export(fh.read())


class Suggestions(unittest.TestCase):
    def test_katet_export(self):
        result = S.suggest(KATET)
        feet = next(x for x in result if x.get("slot") == "FeetSlot")
        self.assertEqual(feet["severity"], "conseil")
        self.assertIn("durabilité 44 %", feet["label"])
        self.assertIn("qualité médiocre", feet["label"])
        self.assertIn("niveau d'objet 4", feet["label"])
        self.assertTrue(any(x.get("slot") == "HeadSlot" and x["label"].startswith("Emplacement vide")
                            for x in result))
        self.assertFalse(any(x.get("slot") in S.EMPTY_SLOT_EXCLUSIONS and x["label"].startswith("Emplacement vide")
                             for x in result))
        talent = next(x for x in result if x["category"] == "talents")
        self.assertEqual((talent["points"], talent["severity"]), (1, "conseil"))

    def test_broken_item_is_urgent(self):
        parsed = {
            "character": {"identity": {"level": 20}},
            "equipment": {"slots": [{
                "slot_name": "HeadSlot", "label": "Head", "empty": False,
                "item": {"id": 1, "name": "Casque"}, "quality": 2, "ilvl": 20,
                "durability": {"current": 0, "max": 10, "pct": 0},
            }]},
        }
        result = S.suggest(parsed)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["severity"], "urgent")
        self.assertIn("objet cassé", result[0]["label"])
        self.assertNotIn("durabilité", result[0]["label"])

    def test_profession_rules(self):
        parsed = {
            "character": {"identity": {"level": 12}},
            "skills": {
                "professions": [],
                "secondary": [{"id": 197, "name": "Couture", "rank": 70, "max": 75}],
            },
        }
        result = S.suggest(parsed)
        self.assertTrue(any(x["label"] == "Ajouter un métier principal" for x in result))
        self.assertTrue(any("Couture : 70/75" in x["label"] for x in result))

    def test_missing_sections_are_tolerated(self):
        self.assertEqual(S.suggest({}), [])
        self.assertEqual(S.suggest(None), [])


if __name__ == "__main__":
    unittest.main()
