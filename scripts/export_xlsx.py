#!/usr/bin/env python3
"""Convertit un export ForeverCharacterExport en classeur Excel.

Usage :
    python scripts/export_xlsx.py thyphen.txt -o fiche-thyphen-forever.xlsx

Le script utilise le parseur du projet et openpyxl. Il ne nécessite pas Excel.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))

import parser as fce

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

SHEET_NAMES = [
    "Lisez-moi",
    "Fiche personnage",
    "Personnage",
    "Statistiques",
    "Équipement",
    "Sacs",
    "Objets sacs",
    "Banque",
    "Quêtes",
    "Talents",
    "Compétences",
    "Recettes",
    "Réputations",
    "Sorts",
    "Détails sorts",
    "Auras",
    "Données brutes",
]

LEFT_SLOTS = ["Head", "Neck", "Shoulder", "Back", "Chest", "Shirt", "Tabard", "Wrist"]
RIGHT_SLOTS = ["Hands", "Waist", "Legs", "Feet", "Ring 1", "Ring 2", "Trinket 1", "Trinket 2"]
WEAPON_SLOTS = ["Main hand", "Off hand", "Ranged/Relic"]
MODERN_SLOT_LABELS = set(LEFT_SLOTS + RIGHT_SLOTS + WEAPON_SLOTS)
SLOT_ALIASES = {"Finger 1": "Ring 1", "Finger 2": "Ring 2"}
PRIMARY_STATS = {
    "strength": "Force",
    "agility": "Agilité",
    "stamina": "Endurance",
    "intellect": "Intelligence",
    "spirit": "Esprit",
}
IDENTITY_KEYS = {
    "name", "realm", "realm (normalized)", "race", "class", "sex (client code)",
    "sex", "faction", "level", "game locale",
}

TITLE_FILL = PatternFill("solid", fgColor="17365D")
HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
SECTION_FILL = PatternFill("solid", fgColor="D9EAF7")
ALT_FILL = PatternFill("solid", fgColor="F3F6FA")
WHITE_BOLD = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, color="FFFFFF", size=16)
SECTION_FONT = Font(bold=True, color="17365D", size=12)
THIN = Side(style="thin", color="D9E2F3")
TABLE_BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def excel_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return "Oui" if value else "Non"
    if isinstance(value, dict):
        if "_missing" in value:
            status = str(value["_missing"])
            reason = value.get("reason")
            return f"<{status}: {reason}>" if reason else f"<{status}>"
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    return value


def slug(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def split_sections(text: str) -> tuple[list[str], dict[str, list[str]]]:
    header, sections, _, _ = fce._split_sections(text)
    return header, sections


def empty_equipment_row(label: str) -> dict[str, Any]:
    return {
        "label": label,
        "name": "",
        "id": None,
        "quality": None,
        "quality_name": "",
        "ilvl": None,
        "durability": None,
        "durability_max": None,
        "durability_pct": None,
        "type": "",
        "invtype": "",
        "stats": "",
        "enchant": "",
        "required": "",
        "linked": False,
        "modifiers": "",
        "details": "",
        "empty": True,
        "raw": "",
    }


def parse_item_attributes(row: dict[str, Any], attrs: str) -> None:
    quality = re.search(r"quality=(\d+)(?:\s+\(([^)]+)\))?", attrs)
    if quality:
        row["quality"] = int(quality.group(1))
        row["quality_name"] = quality.group(2) or ""
    ilvl = re.search(r"\bilvl=(\d+)", attrs)
    if ilvl:
        row["ilvl"] = int(ilvl.group(1))
    durability = re.search(r"durability=(\d+)/(\d+)(?:\s+\((\d+)%\))?", attrs)
    if durability:
        row["durability"] = int(durability.group(1))
        row["durability_max"] = int(durability.group(2))
        row["durability_pct"] = int(durability.group(3)) if durability.group(3) else (
            row["durability"] * 100 // row["durability_max"] if row["durability_max"] else None
        )
    type_match = re.search(r"\btype=(.+)$", attrs)
    if type_match:
        type_text = type_match.group(1).strip()
        inv_match = re.search(r"(INVTYPE_\w+)\s*$", type_text)
        row["invtype"] = inv_match.group(1) if inv_match else ""
        row["type"] = type_text[: inv_match.start()].strip() if inv_match else type_text


def parse_modern_item(row: dict[str, Any], rest: str) -> None:
    row["empty"] = False
    row["raw"] = rest
    if rest == "<empty slot>" or rest.startswith("<empty"):
        row["empty"] = True
        return
    item = re.match(r"^(?P<name>.+?) \((?P<id>\d+)\)(?P<attrs>.*)$", rest)
    if not item:
        row["raw"] = rest
        return
    row["name"] = item.group("name")
    row["id"] = int(item.group("id"))
    parse_item_attributes(row, item.group("attrs"))


def parse_modern_equipment(lines: Iterable[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    slot_pattern = re.compile(
        r"^(?P<label>Head|Neck|Shoulder|Back|Chest|Shirt|Tabard|Wrist|Hands|Waist|Legs|Feet|"
        r"Ring 1|Ring 2|Trinket 1|Trinket 2|Main hand|Off hand|Ranged/Relic):\s+(?P<rest>.*)$"
    )
    for raw in lines:
        if not raw:
            continue
        if not raw[0].isspace():
            current = None
            match = slot_pattern.match(raw.strip())
            if match:
                label = match.group("label")
                current = empty_equipment_row(label)
                parse_modern_item(current, match.group("rest").strip())
                rows.append(current)
            continue
        if current is None:
            continue
        text = raw.strip()
        if text.startswith("Stats:"):
            current["stats"] = text.split(":", 1)[1].strip()
        elif text.startswith("Enchant"):
            enchant = text.split(":", 1)[1].strip() if ":" in text else ""
            current["enchant"] = enchant.replace(
                "Endurance +3 et Armure +24", "STA +3 et Armor +24"
            )
        elif text.startswith("Niveau"):
            current["required"] = text
        elif text.startswith("Li"):
            current["linked"] = True
        elif text.startswith("Modifiers:"):
            current["modifiers"] = text.split(":", 1)[1].strip()
        elif text:
            current["details"] = " | ".join(filter(None, [current["details"], text]))
    present = {row["label"] for row in rows}
    for raw in lines:
        text = raw.strip()
        if text.startswith("Empty slots:"):
            for label in text.split(":", 1)[1].split(","):
                label = label.strip()
                if label in MODERN_SLOT_LABELS and label not in present:
                    rows.append(empty_equipment_row(label))
                    present.add(label)
    return rows


def old_equipment_rows(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    equipment = parsed.get("equipment", {})
    for slot in equipment.get("slots", []):
        label = SLOT_ALIASES.get(slot.get("label", ""), slot.get("label", ""))
        row = empty_equipment_row(label)
        row["empty"] = bool(slot.get("empty"))
        item = slot.get("item")
        if isinstance(item, dict) and "id" in item:
            row["name"] = item.get("name", "")
            row["id"] = item.get("id")
            row["empty"] = False
        elif item is not None:
            row["raw"] = excel_value(item)
            row["empty"] = False
        for key, target in [
            ("quality", "quality"), ("quality_name", "quality_name"), ("ilvl", "ilvl"),
            ("type_text", "type"), ("inv_type", "invtype"),
        ]:
            if slot.get(key) is not None:
                row[target] = slot[key]
        durability = slot.get("durability")
        if isinstance(durability, dict):
            row["durability"] = durability.get("current")
            row["durability_max"] = durability.get("max")
            row["durability_pct"] = durability.get("pct")
        rows.append(row)
    return rows


def equipment_rows(parsed: dict[str, Any], lines: list[str]) -> list[dict[str, Any]]:
    modern = parse_modern_equipment(lines)
    return modern if modern else old_equipment_rows(parsed)


def item_list_rows(lines: Iterable[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    pattern = re.compile(r"^- (?P<name>.+?) \((?P<id>\d+)\) x(?P<count>\d+)(?P<attrs>.*)$")
    for raw in lines:
        match = pattern.match(raw.strip())
        if not match:
            continue
        attrs = match.group("attrs").strip()
        quality = re.search(r"quality=(\d+)", attrs)
        rows.append({
            "name": match.group("name"),
            "id": int(match.group("id")),
            "count": int(match.group("count")),
            "quality": int(quality.group(1)) if quality else None,
            "details": attrs,
        })
    return rows


def bag_rows(lines: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int] | None]:
    items = item_list_rows(lines)
    bags: list[dict[str, Any]] = []
    slots: dict[str, int] | None = None
    header_pattern = re.compile(r"^### Bag (?P<id>-?\d+) \[(?P<token>[^\]]*)\] \"(?P<name>.*?)\"(?P<rest>.*)$")
    for raw in lines:
        text = raw.strip()
        slot_match = re.match(r"slots: (\d+) free / (\d+) total \((\d+) used\)", text)
        if slot_match:
            slots = {"free": int(slot_match.group(1)), "total": int(slot_match.group(2)), "used": int(slot_match.group(3))}
            continue
        match = header_pattern.match(text)
        if not match:
            continue
        rest = match.group("rest")
        size_match = re.search(r"\| size (\d+)", rest)
        free_match = re.search(r"\| free (\d+)", rest)
        unknown_match = re.search(r"\| unknown slots (\d+)", rest)
        bag_item_match = re.search(r"\| bag item: (.*?) \((\d+)\)", rest)
        size = int(size_match.group(1)) if size_match else None
        free = int(free_match.group(1)) if free_match else None
        bags.append({
            "id": int(match.group("id")),
            "token": match.group("token"),
            "name": match.group("name"),
            "bag_item": bag_item_match.group(1) if bag_item_match else "",
            "bag_item_id": int(bag_item_match.group(2)) if bag_item_match else None,
            "size": size,
            "free": free,
            "used": size - free if size is not None and free is not None else None,
            "unknown": int(unknown_match.group(1)) if unknown_match else None,
        })
    return items, bags, slots


def bank_rows(lines: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    tab = ""
    for raw in lines:
        text = raw.strip()
        if text.startswith("### "):
            tab = text[4:].split(" (", 1)[0]
            continue
        for item in item_list_rows([text]):
            item["tab"] = tab
            rows.append(item)
    return rows


def recipe_rows(lines: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    profession = ""
    for raw in lines:
        text = raw.strip()
        profession_match = re.match(r"^(?P<name>.+?) \(professionID (?P<id>\d+)\)", text)
        if profession_match:
            profession = profession_match.group("name")
            continue
        recipe = re.match(r"^- \[recipeID (?P<id>\d+)\] (?P<name>.+)$", text)
        if recipe:
            rows.append({
                "profession": profession,
                "id": int(recipe.group("id")),
                "name": recipe.group("name"),
            })
    return rows


def spell_detail_rows(lines: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    pattern = re.compile(r"^- (?P<name>.+?) \(id=(?P<id>\d+), (?P<group>[^)]+)\)(?P<attrs>.*)$")
    for raw in lines:
        match = pattern.match(raw.strip())
        if match:
            rows.append({
                "name": match.group("name"),
                "id": int(match.group("id")),
                "group": match.group("group"),
                "details": match.group("attrs").strip(),
            })
    return rows


def character_rows(parsed: dict[str, Any]) -> list[list[Any]]:
    character = parsed["character"]
    identity = character["identity"]
    xp = character.get("xp") or {}
    rested = character.get("rested_xp") or {}
    location = character.get("location") or {}
    vitals = character.get("vitals") or {}
    guild = character.get("guild") or {}
    played = character.get("played") or {}
    rows = [
        ["Identité", "Nom", identity.get("name")],
        ["Identité", "Royaume", identity.get("realm")],
        ["Identité", "Royaume normalisé", identity.get("realm_normalized")],
        ["Identité", "Race", (identity.get("race") or {}).get("name")],
        ["Identité", "Classe", (identity.get("class") or {}).get("name")],
        ["Identité", "Faction", identity.get("faction")],
        ["Identité", "Niveau", identity.get("level")],
        ["Identité", "Locale", identity.get("locale")],
        ["Expérience", "XP actuelle", xp.get("current")],
        ["Expérience", "XP maximum", xp.get("max")],
        ["Expérience", "XP restante", rested.get("amount")],
        ["Argent", "Cuivre", character.get("money_copper")],
        ["Localisation", "Zone", location.get("zone")],
        ["Localisation", "Sous-zone", location.get("subzone")],
        ["Localisation", "Position", location.get("position")],
        ["Localisation", "Point de ralliement", location.get("bind")],
        ["Vitaux", "Vie max", vitals.get("health_max")],
        ["Vitaux", "Mana max", vitals.get("power_max")],
        ["Guilde", "Dans une guilde", guild.get("in_guild")],
        ["Guilde", "Nom", guild.get("name")],
        ["Temps de jeu", "Total (secondes)", (played.get("total") or {}).get("seconds")],
        ["Temps de jeu", "Niveau (secondes)", (played.get("level") or {}).get("seconds")],
    ]
    return rows


def statistic_category(key: str) -> str:
    if key in PRIMARY_STATS:
        return "primary stats"
    if key in {"armor", "defense skill", "melee attack power", "ranged attack power", "melee damage", "ranged damage", "attack speed"}:
        return "attack and armor"
    if key.startswith(("crit ", "hit ", "haste ")) or key in {"expertise", "armor penetration"}:
        return "crit, hit, haste"
    if key in {"dodge", "parry", "block"}:
        return "avoidance"
    if key in {"spell power by school", "spell healing", "spell penetration", "mana regen"}:
        return "spell and mana"
    if key in {"health", "health max", "primary power type", "primary power", "primary power max"}:
        return "vitals"
    if key.startswith("played"):
        return "played time"
    return "character"


def statistics_rows(parsed: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for key, value in parsed["character"].get("fields", {}).items():
        if not isinstance(value, dict):
            effective = base = pos = neg = None
        else:
            effective = value.get("effective")
            base = value.get("base") if value.get("base") is not None else value.get("baseline")
            pos = value.get("posBuff")
            neg = value.get("negBuff")
        rows.append([statistic_category(key), key, excel_value(value), effective, base, pos, neg])
    return rows


def quest_rows(parsed: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    quests = parsed.get("quests", {})
    for zone in quests.get("log", []):
        for quest in zone.get("quests", []):
            objectives = quest.get("objectives")
            if isinstance(objectives, list):
                objective_text = "; ".join(
                    f"{item.get('text', '')} ({item.get('current', '')}/{item.get('max', '')})"
                    for item in objectives
                )
            else:
                objective_text = excel_value(objectives)
            rows.append([
                zone.get("zone"), quest.get("id"), quest.get("title"), quest.get("level"),
                quest.get("status"), quest.get("complete"), quest.get("ready_to_turn_in"), objective_text,
            ])
    for quest_id in quests.get("completed_ids", []):
        rows.append(["IDs terminés", quest_id, "", None, "", None, None, ""])
    return rows


def talent_rows(parsed: dict[str, Any]) -> list[list[Any]]:
    talents = parsed.get("talents", {})
    rows: list[list[Any]] = []
    config = talents.get("config") or {}
    if config:
        rows.append(["Configuration", config.get("id"), config.get("name"), "", "", "", str(config.get("trees", ""))])
    points = talents.get("points") or {}
    if points:
        rows.append(["Points", "", "", f"{points.get('spent', '')} dépensés / {points.get('available', '')} disponibles", "", "", ""])
    for talent in talents.get("purchased", []):
        rows.append([
            "Talent", talent.get("node_id"), talent.get("name"),
            f"{talent.get('rank', '')}/{talent.get('max_rank', '')}",
            talent.get("spell_id"), talent.get("entry_id"), "",
        ])
    return rows


def skill_rows(parsed: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for group in parsed.get("skills", {}).get("groups", []):
        for skill in group.get("skills", []):
            rows.append([
                group.get("name"), skill.get("id"), skill.get("name"), skill.get("rank"),
                skill.get("max"), skill.get("cat"), skill.get("parent"),
            ])
    return rows


def reputation_rows(parsed: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for group in parsed.get("reputation", {}).get("groups", []):
        for faction in group.get("factions", []):
            rows.append([
                group.get("name"), faction.get("id"), faction.get("name"), faction.get("standing"),
                faction.get("standing_label"), faction.get("progress"), faction.get("progress_max"),
                faction.get("value"), faction.get("range"), faction.get("watched"),
                faction.get("atWar"), faction.get("active"),
            ])
    return rows


def spell_rows(parsed: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for group in parsed.get("spells", {}).get("groups", []):
        for spell in group.get("spells", []):
            rows.append([
                group.get("name"), group.get("skill_line"), spell.get("id"), spell.get("name"),
                spell.get("rank"), spell.get("passive"), spell.get("tags"),
            ])
    return rows


def aura_rows(parsed: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    auras = parsed.get("auras", {})
    for kind, key in [("Buff", "buffs"), ("Debuff", "debuffs"), ("Pet", "pet_auras")]:
        value = auras.get(key)
        if isinstance(value, list):
            for aura in value:
                rows.append([
                    kind, aura.get("id"), aura.get("name"), aura.get("remaining"),
                    aura.get("total_seconds"), aura.get("source"), aura.get("dispel"),
                ])
        elif value is not None:
            rows.append([kind, "", excel_value(value), "", "", "", ""])
    return rows


def write_table(ws, headers: list[str], rows: Iterable[Iterable[Any]], widths: list[float] | None = None) -> None:
    rows = list(rows)
    for column, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=column, value=header)
        cell.fill = HEADER_FILL
        cell.font = WHITE_BOLD
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = TABLE_BORDER
    for row_number, row in enumerate(rows, 2):
        for column, value in enumerate(row, 1):
            cell = ws.cell(row=row_number, column=column, value=excel_value(value))
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = TABLE_BORDER
            if row_number % 2 == 0:
                cell.fill = ALT_FILL
    if rows:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(rows) + 1}"
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 30
    if widths:
        for index, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(index)].width = width


def add_table_sheet(wb: Workbook, name: str, headers: list[str], rows: Iterable[Iterable[Any]], widths: list[float] | None = None):
    ws = wb.create_sheet(name)
    write_table(ws, headers, rows, widths)
    return ws


def section_title(ws, row: int, text: str, end_column: int = 9) -> None:
    ws.cell(row=row, column=1, value=text)
    ws.cell(row=row, column=1).fill = SECTION_FILL
    ws.cell(row=row, column=1).font = SECTION_FONT
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=end_column)


def equipment_for_sheet(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {SLOT_ALIASES.get(row["label"], row["label"]): row for row in rows}


def fiche_equipment_values(row: dict[str, Any] | None) -> tuple[str, str, str]:
    if not row or row.get("empty"):
        return "Vide", "-", "-"
    name = row.get("name") or row.get("raw") or "Inconnu"
    if row.get("durability") is not None and row.get("durability_max") is not None:
        durability = f"{row['durability']}/{row['durability_max']} ({row.get('durability_pct') or 0} %)"
    else:
        durability = "-"
    stats = row.get("stats") or "-"
    if stats.startswith("<"):
        stats = "-"
    if row.get("enchant"):
        stats = f"{stats} | Enchanté : {row['enchant']}"
    return name, durability, stats


def build_fiche_sheet(wb: Workbook, parsed: dict[str, Any], equipment: list[dict[str, Any]]) -> None:
    ws = wb.create_sheet("Fiche personnage")
    identity = parsed["character"]["identity"]
    name = identity.get("name") or "Personnage"
    realm = identity.get("realm")
    if not isinstance(realm, str):
        realm = ""
    realm = realm.split(" (from", 1)[0]
    ws["A1"] = f"FICHE PERSONNAGE - {str(name).upper()} ({realm.upper()})"
    ws["A1"].fill = TITLE_FILL
    ws["A1"].font = TITLE_FONT
    ws.merge_cells("A1:I1")
    race = (identity.get("race") or {}).get("name", "")
    class_name = (identity.get("class") or {}).get("name", "")
    ws["A3"] = f"Niveau {identity.get('level')} - {race} - {class_name} - {identity.get('faction') or ''}"
    ws.merge_cells("A3:I3")
    section_title(ws, 5, "ÉQUIPEMENT")
    for column, value in enumerate(["Emplacement", "Nom", "Durabilité", "Stats", "", "Emplacement", "Nom", "Durabilité", "Stats"], 1):
        cell = ws.cell(row=6, column=column, value=value)
        cell.fill = HEADER_FILL
        cell.font = WHITE_BOLD
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
    by_slot = equipment_for_sheet(equipment)
    left_labels = ["Tête", "Cou", "Épaule", "Dos", "Torse", "Chemise", "Tabard", "Poignet"]
    right_labels = ["Mains", "Ceinture", "Jambes", "Pieds", "Bague 1", "Bague 2", "Bijou 1", "Bijou 2"]
    for index, (left_label, right_label) in enumerate(zip(left_labels, right_labels), 7):
        left_slot = LEFT_SLOTS[index - 7]
        right_slot = RIGHT_SLOTS[index - 7]
        ws.cell(row=index, column=1, value=left_label)
        for column, value in enumerate(fiche_equipment_values(by_slot.get(left_slot)), 2):
            ws.cell(row=index, column=column, value=value)
        ws.cell(row=index, column=6, value=right_label)
        for column, value in enumerate(fiche_equipment_values(by_slot.get(right_slot)), 7):
            ws.cell(row=index, column=column, value=value)
    section_title(ws, 16, "ARMES")
    for row_number, label, slot in [(17, "Arme main droite", "Main hand"), (18, "Arme main gauche", "Off hand"), (19, "À distance / relique", "Ranged/Relic")]:
        ws.cell(row=row_number, column=1, value=label)
        for column, value in enumerate(fiche_equipment_values(by_slot.get(slot)), 2):
            ws.cell(row=row_number, column=column, value=value)
    section_title(ws, 21, "STATISTIQUES PRINCIPALES")
    for column, value in enumerate(["Stat", "Base", "Effective", "Buff positif", "Buff négatif"], 1):
        cell = ws.cell(row=22, column=column, value=value)
        cell.fill = HEADER_FILL
        cell.font = WHITE_BOLD
    primary = parsed["character"].get("primary_stats", {})
    for row_number, (key, label) in enumerate(PRIMARY_STATS.items(), 23):
        stat = primary.get(key) or {}
        ws.cell(row=row_number, column=1, value=label)
        ws.cell(row=row_number, column=2, value=stat.get("base"))
        ws.cell(row=row_number, column=3, value=stat.get("effective"))
        ws.cell(row=row_number, column=4, value=stat.get("posBuff"))
        ws.cell(row=row_number, column=5, value=stat.get("negBuff"))
    section_title(ws, 29, "ARMURE")
    armor = parsed["character"].get("fields", {}).get("armor", {})
    if not isinstance(armor, dict):
        armor = {"effective": armor}
    for row_number, (label, key) in enumerate([("Effective", "effective"), ("Baseline", "baseline"), ("Réel", "real"), ("Bonus", "bonus")], 30):
        ws.cell(row=row_number, column=1, value=label)
        ws.cell(row=row_number, column=2, value=armor.get(key))
    talents = parsed.get("talents", {})
    section_title(ws, 35, "TALENTS")
    config = talents.get("config") or {}
    points = talents.get("points") or {}
    ws["A36"] = config.get("name", "")
    ws["F36"] = f"{points.get('spent', '')} points dépensés / {points.get('available', '')} disponible(s)"
    section_title(ws, 38, "MÉTIERS ET COMPÉTENCES SECONDAIRES")
    skills = parsed.get("skills", {})
    row_number = 39
    for group_name, key in [("Métiers", "professions"), ("Compétences secondaires", "secondary")]:
        for skill in skills.get(key, []):
            ws.cell(row=row_number, column=1, value=skill.get("name"))
            ws.cell(row=row_number, column=4, value=f"{skill.get('rank')}/{skill.get('max')}")
            ws.cell(row=row_number, column=7, value=group_name)
            row_number += 1
    meta = parsed["meta"]
    ws.cell(row=row_number + 1, column=1, value=f"Source : {meta.get('captured')} — ForeverCharacterExport {meta.get('addon_version')}")
    ws.cell(row=row_number + 2, column=1, value=f"Avertissements du parseur : {len(parsed.get('warnings', []))}")
    for column, width in enumerate([22, 38, 18, 55, 4, 22, 38, 18, 55], 1):
        ws.column_dimensions[get_column_letter(column)].width = width
    for row in ws.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def build_readme_sheet(wb: Workbook, parsed: dict[str, Any], source: Path) -> None:
    ws = wb.create_sheet("Lisez-moi")
    identity = parsed["character"]["identity"]
    meta = parsed["meta"]
    rows = [
        ["Fichier source", str(source)],
        ["Personnage", identity.get("name")],
        ["Royaume", identity.get("realm")],
        ["Addon", meta.get("addon_version")],
        ["Jeu", meta.get("game_version")],
        ["Build", meta.get("build")],
        ["Capturé", meta.get("captured")],
        ["Export complet", meta.get("complete")],
        ["Sections manquantes", ", ".join(parsed.get("missing_sections", [])) or "Aucune"],
        ["Avertissements", "\n".join(parsed.get("warnings", [])) or "Aucun"],
        ["Utilisation", "python scripts/export_xlsx.py export.txt -o fiche.xlsx"],
    ]
    write_table(ws, ["Champ", "Valeur"], rows, [28, 120])


def build_workbook(text: str, source: Path = Path("export.txt")) -> Workbook:
    parsed = fce.parse_export(text)
    _, sections = split_sections(text)
    equipment = equipment_rows(parsed, sections.get("equipment", []))
    bag_items, bags, bag_slots = bag_rows(sections.get("bags", []))
    if not bag_items:
        bag_items = parsed.get("bags", {}).get("items", [])
    if not bags:
        bags = parsed.get("bags", {}).get("bags", [])
    if bag_slots is None:
        bag_slots = parsed.get("bags", {}).get("slots")
    bank = bank_rows(sections.get("bank", []))
    recipes = recipe_rows(sections.get("professions", []) + sections.get("skills", []))
    spell_details = spell_detail_rows(sections.get("spelldetails", []))

    wb = Workbook()
    wb.remove(wb.active)
    build_readme_sheet(wb, parsed, source)
    build_fiche_sheet(wb, parsed, equipment)
    add_table_sheet(wb, "Personnage", ["Catégorie", "Champ", "Valeur"], character_rows(parsed), [22, 32, 100])
    add_table_sheet(
        wb, "Statistiques", ["Catégorie", "Champ", "Valeur brute", "Effective", "Base", "Buff positif", "Buff négatif"],
        statistics_rows(parsed), [24, 32, 85, 14, 14, 14, 14],
    )
    equipment_table = [[
        row.get("label"), row.get("name"), row.get("id"), row.get("quality"), row.get("quality_name"),
        row.get("ilvl"), row.get("durability"), row.get("durability_max"), row.get("durability_pct"),
        row.get("type"), row.get("invtype"), row.get("stats"), row.get("enchant"), row.get("required"),
        row.get("linked"), row.get("modifiers"), row.get("details") or row.get("raw"),
    ] for row in equipment]
    add_table_sheet(
        wb, "Équipement",
        ["Emplacement", "Objet", "ID", "Qualité", "Qualité nom", "ilvl", "Durabilité", "Max", "%", "Type", "INVTYPE", "Stats", "Enchantement", "Niveau requis", "Lié", "Modificateurs", "Détails"],
        equipment_table, [18, 42, 12, 10, 16, 10, 12, 10, 10, 28, 22, 45, 32, 22, 10, 28, 60],
    )
    bag_table = [[
        bag.get("id"), bag.get("token"), bag.get("name"), bag.get("bag_item"), bag.get("bag_item_id"),
        bag.get("size"), bag.get("free"), bag.get("used"), bag.get("unknown"),
    ] for bag in bags]
    add_table_sheet(wb, "Sacs", ["ID", "Token", "Nom", "Sac contenu", "ID sac", "Taille", "Libres", "Utilisées", "Inconnues"], bag_table, [10, 20, 32, 32, 12, 10, 10, 12, 12])
    if bag_slots:
        ws = wb["Sacs"]
        ws.cell(row=len(bag_table) + 3, column=1, value="Total des sacs")
        ws.cell(row=len(bag_table) + 3, column=2, value=excel_value(bag_slots))
    add_table_sheet(
        wb, "Objets sacs", ["Objet", "ID", "Quantité", "Qualité", "Détails"],
        [[item.get("name"), item.get("id"), item.get("count"), item.get("quality"), item.get("details")] for item in bag_items],
        [48, 12, 12, 12, 60],
    )
    bank_table = [[
        row.get("tab"), row.get("name"), row.get("id"), row.get("count"), row.get("quality"), row.get("details"),
    ] for row in bank]
    if not bank_table:
        bank_table = [["Info", "", "", "", "", line] for line in sections.get("bank", [])]
    add_table_sheet(wb, "Banque", ["Onglet", "Objet", "ID", "Quantité", "Qualité", "Détails"], bank_table, [28, 48, 12, 12, 12, 80])
    add_table_sheet(
        wb, "Quêtes", ["Zone", "ID", "Titre", "Niveau", "Statut", "Terminée", "À rendre", "Objectifs"],
        quest_rows(parsed), [32, 12, 48, 10, 22, 12, 12, 90],
    )
    add_table_sheet(wb, "Talents", ["Type", "ID", "Nom", "Rang / points", "Sort ID", "Entrée", "Détails"], talent_rows(parsed), [20, 14, 42, 28, 14, 14, 40])
    add_table_sheet(wb, "Compétences", ["Groupe", "ID", "Nom", "Rang", "Max", "Catégorie", "Parent"], skill_rows(parsed), [32, 12, 42, 12, 12, 14, 14])
    add_table_sheet(wb, "Recettes", ["Métier", "Recipe ID", "Nom"], [[row.get("profession"), row.get("id"), row.get("name")] for row in recipes], [32, 14, 60])
    add_table_sheet(
        wb, "Réputations",
        ["Groupe", "ID", "Faction", "Standing", "Label", "Progression", "Max", "Valeur", "Range", "Suivie", "Guerre", "Active"],
        reputation_rows(parsed), [28, 12, 42, 12, 18, 14, 14, 14, 18, 12, 12, 12],
    )
    add_table_sheet(wb, "Sorts", ["Groupe", "Skill line", "ID", "Nom", "Rang", "Passif", "Tags"], spell_rows(parsed), [32, 12, 14, 48, 12, 12, 40])
    add_table_sheet(wb, "Détails sorts", ["Nom", "ID", "Groupe", "Détails"], [[row.get("name"), row.get("id"), row.get("group"), row.get("details")] for row in spell_details], [48, 14, 32, 120])
    add_table_sheet(wb, "Auras", ["Type", "ID", "Nom / état", "Restant", "Durée totale", "Source", "Dispel"], aura_rows(parsed), [14, 14, 60, 18, 16, 24, 18])
    raw_rows = [[number, line] for number, line in enumerate(text.splitlines(), 1)]
    add_table_sheet(wb, "Données brutes", ["Ligne", "Contenu"], raw_rows, [12, 140])
    return wb


def default_output(parsed: dict[str, Any], source: Path) -> Path:
    identity = parsed["character"]["identity"]
    name = slug(identity.get("name")) or "personnage"
    realm = identity.get("realm_normalized")
    if not isinstance(realm, str) or not realm:
        realm = identity.get("realm")
    if isinstance(realm, str):
        realm = realm.split(" (from", 1)[0]
    realm_slug = slug(realm)
    suffix = f"-{realm_slug}" if realm_slug else ""
    return source.with_name(f"fiche-{name}{suffix}.xlsx")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Fichier texte ForeverCharacterExport")
    parser.add_argument("-o", "--output", type=Path, help="Classeur XLSX de destination")
    args = parser.parse_args(argv)
    try:
        text = args.input.read_text(encoding="utf-8-sig")
        parsed = fce.parse_export(text)
        output = args.output or default_output(parsed, args.input)
        workbook = build_workbook(text, args.input)
        output.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(output)
        load_workbook(output, read_only=True).close()
    except (OSError, fce.ExportError, ValueError) as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    print(output)
    print(f"Avertissements du parseur : {len(parsed.get('warnings', []))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
