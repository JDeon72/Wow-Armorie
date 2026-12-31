import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "api"))
sys.path.insert(0, str(HERE.parent / "scripts"))

try:
    import openpyxl
except ImportError:
    export_xlsx = None
else:
    import export_xlsx

TEXT = (HERE / "fixtures" / "export-katet.txt").read_text(encoding="utf-8")
MODERN_TEXT = """# ForeverCharacterExport 0.11.0 | WoW 1.60.1 (build 71619, interface 16001)
# captured 2026-12-31 12:47:42 (client local) | epoch 1798717662

## character
name: Thyphen
realm: Forever
realm (normalized): <empty>
race: Elfe de la nuit (token NightElf, id 4)
class: Druidesse (token DRUID, id 11)
faction: Alliance (localized Alliance)
level: 31

## equipment
Head: Casque de défenseur en cuir (252455)  quality=3 (Rare)  ilvl=30  durability=25/60 (41%)  type=Armure/Cuir INVTYPE_HEAD
  Stats: +12 STR, +13 STA, +84 Armor
  Enchanté : Endurance +3 et Armure +24
Empty slots: Tabard

## bags
slots: 30 free / 70 total (40 used)
- Bois simple (4470) x3 quality=1
### Bag 0 [Backpack] \"Sac à dos\" | size 20 | free 20 | unknown slots 0

## bank
### Character bank (BankType 0)
- Asticots (6530) x7 quality=1
# end
"""


@unittest.skipIf(export_xlsx is None, "openpyxl n'est pas installé")
class ExportXlsxTests(unittest.TestCase):
    def test_katet_workbook(self):
        workbook = export_xlsx.build_workbook(TEXT, Path("export-katet.txt"))
        self.assertEqual(workbook.sheetnames, export_xlsx.SHEET_NAMES)
        self.assertEqual(workbook["Personnage"]["C2"].value, "Katet")
        equipment = list(workbook["Équipement"].iter_rows(min_row=2, values_only=True))
        chest = next(row for row in equipment if row[0] == "Chest")
        self.assertEqual(chest[1], "Robe blanche en lin")
        self.assertEqual(chest[2], 6241)
        self.assertEqual(workbook["Objets sacs"].max_row, 20)
        self.assertEqual(workbook["Données brutes"].max_row, len(TEXT.splitlines()) + 1)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "katet.xlsx"
            workbook.save(output)
            reopened = openpyxl.load_workbook(output, read_only=True)
            self.assertEqual(reopened.sheetnames, export_xlsx.SHEET_NAMES)
            reopened.close()

    def test_modern_workbook(self):
        workbook = export_xlsx.build_workbook(MODERN_TEXT, Path("thyphen.txt"))
        self.assertEqual(workbook.sheetnames, export_xlsx.SHEET_NAMES)
        self.assertEqual(workbook["Fiche personnage"]["A1"].value, "FICHE PERSONNAGE - THYPHEN (FOREVER)")
        equipment = list(workbook["Équipement"].iter_rows(min_row=2, values_only=True))
        head = next(row for row in equipment if row[0] == "Head")
        self.assertEqual(head[1], "Casque de défenseur en cuir")
        self.assertEqual(head[12], "STA +3 et Armor +24")
        self.assertEqual(workbook["Objets sacs"]["A2"].value, "Bois simple")
        self.assertEqual(workbook["Banque"]["B2"].value, "Asticots")

    def test_modern_equipment_and_enchant(self):
        rows = export_xlsx.parse_modern_equipment([
            "Head: Casque de défenseur en cuir (252455)  quality=3 (Rare)  ilvl=30  durability=25/60 (41%)  type=Armure/Cuir INVTYPE_HEAD",
            "  Stats: +12 STR, +13 STA, +84 Armor",
            "  Enchanté : Endurance +3 et Armure +24",
            "  Niveau 25 requis",
            "  Lié",
            "Empty slots: Tabard, Off hand",
        ])
        head = next(row for row in rows if row["label"] == "Head")
        self.assertEqual(head["name"], "Casque de défenseur en cuir")
        self.assertEqual(head["id"], 252455)
        self.assertEqual(head["durability"], 25)
        self.assertEqual(head["durability_max"], 60)
        self.assertEqual(head["stats"], "+12 STR, +13 STA, +84 Armor")
        self.assertEqual(head["enchant"], "STA +3 et Armor +24")
        self.assertEqual(head["required"], "Niveau 25 requis")
        self.assertTrue(head["linked"])
        self.assertTrue(next(row for row in rows if row["label"] == "Tabard")["empty"])
        self.assertTrue(next(row for row in rows if row["label"] == "Off hand")["empty"])

    def test_modern_bags_and_bank(self):
        bag_lines = [
            "slots: 30 free / 70 total (40 used)",
            "- Bois simple (4470) x3 quality=1",
            "- Potion de soins (929) x6 quality=1 bound no vendor value",
            "### Bag 0 [Backpack] \"Sac à dos\" | size 20 | free 20 | unknown slots 0",
        ]
        items, bags, slots = export_xlsx.bag_rows(bag_lines)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1]["details"], "quality=1 bound no vendor value")
        self.assertEqual(bags[0]["used"], 0)
        self.assertEqual(slots["total"], 70)
        bank = export_xlsx.bank_rows([
            "### Character bank (BankType 0)",
            "- Asticots (6530) x7 quality=1",
        ])
        self.assertEqual(bank[0]["tab"], "Character bank")
        self.assertEqual(bank[0]["name"], "Asticots")
        self.assertEqual(bank[0]["count"], 7)

    def test_recipes_and_spell_details(self):
        recipes = export_xlsx.recipe_rows([
            "Secourisme (professionID 129) [stale snapshot] | skill line 129",
            "- [recipeID 3275] Bandage en lin",
        ])
        self.assertEqual(recipes, [{"profession": "Secourisme", "id": 3275, "name": "Bandage en lin"}])
        details = export_xlsx.spell_detail_rows([
            "- Balayage (id=780, Combat farouche) cast=instant, range=8–25, cost=15 RAGE, learned level=24",
        ])
        self.assertEqual(details[0]["id"], 780)
        self.assertIn("cost=15 RAGE", details[0]["details"])


if __name__ == "__main__":
    unittest.main()
