"""Suggestions d'amélioration calculées localement depuis un export analysé."""
from __future__ import annotations

from typing import Any

EMPTY_SLOT_EXCLUSIONS = {"TabardSlot", "ShirtSlot", "AmmoSlot"}
SEVERITY_RANK = {"urgent": 0, "conseil": 1, "info": 2}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _equipment_suggestions(parsed: dict, level: Any) -> list[dict]:
    equipment = parsed.get("equipment")
    if not isinstance(equipment, dict) or not isinstance(equipment.get("slots"), list):
        return []
    result = []
    for slot in equipment["slots"]:
        if not isinstance(slot, dict):
            continue
        slot_name = slot.get("slot_name")
        if not isinstance(slot_name, str):
            continue
        if slot.get("empty") is True:
            if slot_name not in EMPTY_SLOT_EXCLUSIONS:
                result.append({
                    "category": "equipment",
                    "severity": "info",
                    "label": f"Emplacement vide : {slot.get('label') or slot_name}",
                    "slot": slot_name,
                })
            continue
        item = slot.get("item")
        if not isinstance(item, dict) or "_missing" in item:
            continue
        reasons = []
        broken = False
        low_durability = False
        durability = slot.get("durability")
        if isinstance(durability, dict):
            current = durability.get("current")
            maximum = durability.get("max")
            pct = durability.get("pct")
            if _is_number(current) and _is_number(maximum) and maximum > 0 and current <= 0:
                reasons.append("objet cassé")
                broken = True
            elif _is_number(pct) and pct < 50:
                reasons.append(f"durabilité {pct} %")
                low_durability = True
        poor_quality = slot.get("quality") == 0
        if poor_quality:
            reasons.append("qualité médiocre")
        ilvl = slot.get("ilvl")
        if _is_number(ilvl) and _is_number(level) and ilvl + 5 < level:
            reasons.append(f"niveau d'objet {ilvl} pour niveau {level}")
        if not reasons:
            continue
        severity = "urgent" if broken else "conseil" if low_durability or poor_quality else "info"
        result.append({
            "category": "equipment",
            "severity": severity,
            "label": f"{item.get('name') or slot_name} : {', '.join(reasons)}",
            "slot": slot_name,
            "item_id": item.get("id"),
        })
    return result


def _skill_suggestions(parsed: dict, level: Any) -> list[dict]:
    skills = parsed.get("skills")
    if not isinstance(skills, dict):
        return []
    result = []
    professions = skills.get("professions")
    if isinstance(professions, list) and not professions and _is_number(level) and level >= 10:
        result.append({
            "category": "skills",
            "severity": "info",
            "label": "Ajouter un métier principal",
        })
    for group in ("professions", "secondary"):
        rows = skills.get(group)
        if not isinstance(rows, list):
            continue
        for skill in rows:
            if not isinstance(skill, dict):
                continue
            name = skill.get("name")
            rank = skill.get("rank")
            maximum = skill.get("max")
            if not isinstance(name, str) or not _is_number(rank) or not _is_number(maximum):
                continue
            if maximum > 0 and 0 < maximum - rank <= 5:
                result.append({
                    "category": "skills",
                    "severity": "info",
                    "label": f"{name} : {rank}/{maximum}, proche du plafond",
                    "skill_id": skill.get("id"),
                })
    return result


def _talent_suggestions(parsed: dict) -> list[dict]:
    talents = parsed.get("talents")
    points = talents.get("points") if isinstance(talents, dict) else None
    available = points.get("available") if isinstance(points, dict) else None
    if not _is_number(available) or available <= 0:
        return []
    available = int(available)
    label = f"{available} point de talent disponible" if available == 1 else f"{available} points de talent disponibles"
    return [{"category": "talents", "severity": "conseil", "label": label, "points": available}]


def suggest(parsed: dict) -> list[dict]:
    """Renvoie des suggestions déterministes, triées par gravité."""
    if not isinstance(parsed, dict):
        return []
    character = parsed.get("character")
    identity = character.get("identity") if isinstance(character, dict) else None
    level = identity.get("level") if isinstance(identity, dict) else None
    result = _equipment_suggestions(parsed, level) + _skill_suggestions(parsed, level) + _talent_suggestions(parsed)
    return sorted(result, key=lambda x: (SEVERITY_RANK.get(x["severity"], 3), x["category"], x["label"]))
