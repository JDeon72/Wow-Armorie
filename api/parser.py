"""Parseur de l'export texte de l'addon ForeverCharacterExport (testé sur 0.3.0).

Entrée : le texte collé par le joueur.
Sortie : un dict JSON-sérialisable (voir parse_export), plus summarize() pour
la ligne de résumé stockée dans character_imports.

Principes :
- Tolérant : section absente, ligne inconnue, version d'addon différente → on
  continue et on remonte un avertissement dans result["warnings"].
- Fidèle aux états de l'addon : une valeur « <empty: …> », « <not_collected: …> »,
  « <restricted: …> », « <unsupported> » ou « <error> » devient un dict
  {"_missing": "<état>", "reason": "...", "api": "..."}. « non collecté » n'est
  JAMAIS traité comme « vide » (voir is_missing / missing_status).
- Les noms sont localisés (frFR dans l'exemple) : la logique s'appuie sur les
  jetons (PRIEST, Gnome…) et les identifiants numériques, pas sur les libellés.
- Sans dépendance externe (bibliothèque standard uniquement).

Usage en ligne de commande :
    python parser.py export.txt            # JSON complet
    python parser.py export.txt --summary  # résumé d'import
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any

PARSER_VERSION = 1
SUPPORTED_ADDON_VERSION = "0.3.0"
MAX_UNMATCHED_WARNINGS = 8  # par section

EXPECTED_SECTIONS = (
    "character", "equipment", "bags", "bank", "quests", "talents", "spells",
    "pet", "actionbars", "skills", "reputation", "currency", "auras",
    "flightpaths", "addons", "coverage",
)


class ExportError(ValueError):
    """Export inutilisable (message en français, affichable au joueur)."""


# --------------------------------------------------------------------------
# États « valeur manquante »
# --------------------------------------------------------------------------

_TAG_RE = re.compile(
    r"^<(empty|not_collected|restricted|unsupported|error)(?::\s*([^>]*))?>"
)
_API_SUFFIX_RE = re.compile(r"\s*\[([^\[\]]+)\]$")


def missing(status: str, reason: str = "", api: str | None = None) -> dict:
    return {"_missing": status, "reason": reason, "api": api}


def is_missing(value: Any) -> bool:
    return isinstance(value, dict) and "_missing" in value


def missing_status(value: Any) -> str | None:
    return value["_missing"] if is_missing(value) else None


def parse_tag(raw: str) -> dict | None:
    m = _TAG_RE.match(raw.strip())
    if not m:
        return None
    reason = (m.group(2) or "").strip()
    api = None
    am = _API_SUFFIX_RE.search(reason)
    if am:
        api = am.group(1)
        reason = reason[: am.start()].strip()
    return missing(m.group(1), reason, api)


# --------------------------------------------------------------------------
# Valeurs génériques
# --------------------------------------------------------------------------

_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_PAIR_RE = re.compile(r"(?<![\w.])([A-Za-z0-9_]+)=([^\s,;\]\)]+)")


def to_number(text: str) -> int | float | None:
    t = text.strip()
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if re.fullmatch(r"-?\d+\.\d+", t):
        return float(t)
    return None


def _pair_value(text: str) -> Any:
    if text == "<nil>":
        return None
    t = text[:-1] if text.endswith("%") else text
    n = to_number(t)
    return n if n is not None else text


def split_kv(line: str) -> tuple[str, str] | None:
    idx = line.find(": ")
    if idx >= 0:
        return line[:idx].strip(), line[idx + 2:].strip()
    if line.endswith(":"):
        return line[:-1].strip(), ""
    return None


def parse_value(raw: str) -> Any:
    raw = raw.strip()
    tag = parse_tag(raw)
    if tag:
        return tag
    if raw in ("true", "false"):
        return raw == "true"
    n = to_number(raw)
    if n is not None:
        return n
    m = re.match(r"^(-?\d+(?:\.\d+)?)%", raw)
    if m:
        return float(m.group(1))
    pairs = _PAIR_RE.findall(raw)
    if len(pairs) >= 2:
        return {k: _pair_value(v) for k, v in pairs}
    return raw


class _Ctx:
    """Collecte des avertissements, avec plafond par section."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self._unmatched: dict[str, int] = {}

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def unmatched(self, section: str, line: str) -> None:
        n = self._unmatched.get(section, 0) + 1
        self._unmatched[section] = n
        if n <= MAX_UNMATCHED_WARNINGS:
            self.warnings.append(f"[{section}] ligne non reconnue : {line.strip()[:120]}")

    def finish(self) -> list[str]:
        for section, n in self._unmatched.items():
            if n > MAX_UNMATCHED_WARNINGS:
                self.warnings.append(
                    f"[{section}] … et {n - MAX_UNMATCHED_WARNINGS} autres lignes non reconnues"
                )
        return self.warnings


# --------------------------------------------------------------------------
# Découpage du texte en en-tête + sections
# --------------------------------------------------------------------------

_SECTION_RE = re.compile(r"^## (?P<name>\S+)(?:\s+\[(?P<cov>.*)\])?\s*$")
_HEAD_RE = re.compile(
    r"^# ForeverCharacterExport (?P<addon>\S+) \| WoW (?P<wow>\S+) "
    r"\(build (?P<build>\d+), interface (?P<interface>\d+)\)"
)


def _split_sections(text: str) -> tuple[list[str], dict[str, list[str]], dict[str, str], bool]:
    header: list[str] = []
    sections: dict[str, list[str]] = {}
    covs: dict[str, str] = {}
    current: list[str] | None = None
    complete = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.strip() == "# end":
            complete = True
            continue
        m = _SECTION_RE.match(line)
        if m:
            name = m.group("name")
            if name in sections:  # section répétée : on conserve la première
                current = []
                continue
            current = sections.setdefault(name, [])
            covs[name] = m.group("cov") or ""
            continue
        if current is None:
            if line.strip():
                header.append(line)
        else:
            current.append(line)
    return header, sections, covs, complete


def _parse_header(header: list[str]) -> dict:
    meta: dict[str, Any] = {
        "addon_version": None, "game_version": None, "build": None,
        "interface": None, "captured": None, "captured_epoch": None,
        "runtime_verified": None,
    }
    for line in header:
        m = _HEAD_RE.match(line)
        if m:
            meta["addon_version"] = m.group("addon")
            meta["game_version"] = m.group("wow")
            meta["build"] = int(m.group("build"))
            meta["interface"] = int(m.group("interface"))
            continue
        m = re.match(r"^# captured (?P<ts>.+?) \(client local\)(?: \| epoch (?P<ep>\d+))?", line)
        if m:
            meta["captured"] = m.group("ts")
            meta["captured_epoch"] = int(m.group("ep")) if m.group("ep") else None
            continue
        m = re.match(r"^# addon runtime-verified: (true|false)", line)
        if m:
            meta["runtime_verified"] = m.group(1) == "true"
    return meta


def _parse_counts(cov: str) -> dict:
    return {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", cov)}


# --------------------------------------------------------------------------
# Personnage
# --------------------------------------------------------------------------

_TOKEN_ID_RE = re.compile(r"^(?P<name>.+?) \(token (?P<token>[^,)]+), id (?P<id>\d+)\)$")


def _token_id(value: Any) -> dict | None:
    if not isinstance(value, str):
        return None
    m = _TOKEN_ID_RE.match(value)
    if not m:
        return None
    return {"name": m.group("name"), "token": m.group("token").strip(), "id": int(m.group("id"))}


def _parse_money_text(text: str) -> int | None:
    m = re.fullmatch(r"(?:(\d+)g)?\s*(?:(\d+)s)?\s*(?:(\d+)c)?", text.strip())
    if not m or not any(m.groups()):
        return None
    g, s, c = (int(x) if x else 0 for x in m.groups())
    return g * 10000 + s * 100 + c


def _parse_played(value: Any) -> Any:
    if is_missing(value) or not isinstance(value, str):
        return value
    m = re.search(r"\((\d+) seconds\)", value)
    if not m:
        return value
    state = "live" if "[live" in value else "stale" if "[stale" in value else "unknown"
    note = re.search(r"\[([^\]]*)\]", value)
    return {"seconds": int(m.group(1)), "state": state, "note": note.group(1) if note else None}


def parse_character(lines: list[str], ctx: _Ctx) -> dict:
    fields: dict[str, Any] = {}
    for line in lines:
        s = line.strip()
        if not s or s.startswith("-- "):
            continue
        kv = split_kv(s)
        if not kv:
            ctx.unmatched("character", s)
            continue
        key, raw = kv
        fields[key] = parse_value(raw)

    def get(key: str) -> Any:
        return fields.get(key)

    ident: dict[str, Any] = {
        "name": get("name"),
        "realm": get("realm"),
        "realm_normalized": get("realm (normalized)"),
        "race": _token_id(get("race")),
        "class": _token_id(get("class")),
        "faction": None, "faction_localized": None,
        "sex_raw": None,
        "level": get("level") if isinstance(get("level"), int) else None,
        "locale": get("game locale"),
    }
    fac = get("faction")
    if isinstance(fac, str):
        m = re.match(r"^(?P<t>.+?) \(localized (?P<l>.+)\)$", fac)
        ident["faction"] = m.group("t") if m else fac
        ident["faction_localized"] = m.group("l") if m else None
    sex = get("sex")
    if isinstance(sex, int):
        ident["sex_raw"] = sex
    elif isinstance(sex, str):
        m = re.match(r"^(\d+)", sex)
        ident["sex_raw"] = int(m.group(1)) if m else None
    if not ident["realm_normalized"] and isinstance(ident["realm"], str):
        ident["realm_normalized"] = re.sub(r"[^0-9A-Za-z]", "", ident["realm"])

    xp = None
    m = re.match(r"^(\d+) / (\d+) \(([\d.]+)%\)", str(get("xp") or ""))
    if m:
        xp = {"current": int(m.group(1)), "max": int(m.group(2)), "pct": float(m.group(3))}
    rested = None
    m = re.match(r"^(\d+) \(([\d.]+)%", str(get("rested xp") or ""))
    if m:
        rested = {"amount": int(m.group(1)), "pct": float(m.group(2))}

    copper = get("money (raw copper)")
    if not isinstance(copper, int):
        copper = _parse_money_text(str(get("money") or "")) if isinstance(get("money"), str) else None

    power_type = None
    m = re.match(r"^(\d+) \(token (\w+)\)", str(get("primary power type") or ""))
    if m:
        power_type = {"id": int(m.group(1)), "token": m.group(2)}

    stats_primary: dict[str, Any] = {}
    for key in ("strength", "agility", "stamina", "intellect", "spirit"):
        if isinstance(get(key), dict):
            stats_primary[key] = get(key)

    return {
        "identity": ident,
        "xp": xp,
        "xp_to_next": get("xp to next level"),
        "rested_xp": rested,
        "resting": get("resting"),
        "money_copper": copper,
        "location": {
            "zone": get("zone"), "subzone": get("subzone"), "map_id": get("map ID"),
            "map_name": get("map name"), "position": get("map position"),
            "bind": get("bind location (hearthstone)"),
        },
        "vitals": {
            "health": get("health"), "health_max": get("health max"),
            "power_type": power_type, "power": get("primary power"),
            "power_max": get("primary power max"),
        },
        "guild": {"in_guild": get("in guild"), "name": get("guild")},
        "played": {
            "total": _parse_played(get("played total")),
            "level": _parse_played(get("played this level")),
        },
        "primary_stats": stats_primary,
        "fields": fields,  # toutes les valeurs brutes analysées, clés d'origine
    }


# --------------------------------------------------------------------------
# Équipement
# --------------------------------------------------------------------------

_SLOT_RE = re.compile(
    r"^(?P<label>.+?) \((?P<slot_name>\w+), slot (?P<slot>\d+)\): (?P<rest>.*)$"
)
_ITEM_RE = re.compile(r"^(?P<name>.+?) \((?P<id>\d+)\)(?:\s+(?P<attrs>.*))?$")
_NON_GEAR_SLOTS = {"AmmoSlot"}
_NOT_COUNTED_IN_ILVL = {"ShirtSlot", "TabardSlot", "AmmoSlot"}
QUALITY_NAMES = {0: "Poor", 1: "Common", 2: "Uncommon", 3: "Rare", 4: "Epic", 5: "Legendary"}


def _parse_item_attrs(attrs: str) -> dict:
    out: dict[str, Any] = {}
    m = re.search(r"quality=(\d+) \((\w+)\)", attrs)
    if m:
        out["quality"] = int(m.group(1))
        out["quality_name"] = m.group(2)
    m = re.search(r"ilvl=(\d+)", attrs)
    out["ilvl"] = int(m.group(1)) if m else None
    m = re.search(r"durability=(\d+)/(\d+)", attrs)
    if m:
        cur, mx = int(m.group(1)), int(m.group(2))
        out["durability"] = {"current": cur, "max": mx,
                             "pct": (cur * 100 // mx) if mx else None}
    else:
        out["durability"] = None
    m = re.search(r"type=(.+)$", attrs)
    if m:
        t = m.group(1).strip()
        im = re.search(r"\b(INVTYPE_\w+)\s*$", t)
        out["inv_type"] = im.group(1) if im else None
        out["type_text"] = t[: im.start()].strip() if im else t
    m = re.search(r"count=(\d+)", attrs)
    if m:
        out["count"] = int(m.group(1))
    return out


def parse_equipment(lines: list[str], ctx: _Ctx) -> dict:
    slots: list[dict] = []
    flags: dict[str, Any] = {}
    export_summary: dict[str, Any] = {}
    for line in lines:
        s = line.strip()
        if not s:
            continue
        m = _SLOT_RE.match(s)
        if m:
            slot = {
                "slot": int(m.group("slot")), "slot_name": m.group("slot_name"),
                "label": m.group("label"), "empty": False, "item": None,
            }
            rest = m.group("rest").strip()
            if rest == "<empty slot>":
                slot["empty"] = True
            elif rest.startswith("<"):  # ex. munitions : lien d'objet indisponible
                slot["item"] = parse_tag(rest) or missing("not_collected", rest)
                am = re.search(r"count=(\d+)", rest)
                if am:
                    slot["count"] = int(am.group(1))
            else:
                im = _ITEM_RE.match(rest)
                if im:
                    slot["item"] = {"id": int(im.group("id")), "name": im.group("name")}
                    slot.update(_parse_item_attrs(im.group("attrs") or ""))
                else:
                    ctx.unmatched("equipment", s)
                    slot["raw"] = rest
            slots.append(slot)
            continue
        if s.startswith("summary:"):
            body = s[len("summary:"):]
            m2 = re.search(r"equipped (\d+)/(\d+) slots, empty (\d+), unresolved (\d+)", body)
            if m2:
                export_summary.update(equipped=int(m2.group(1)), total=int(m2.group(2)),
                                      empty=int(m2.group(3)), unresolved=int(m2.group(4)))
            m2 = re.search(r"lowest durability (\d+)% \((\w+)\)", body)
            if m2:
                export_summary["lowest_durability_pct"] = int(m2.group(1))
                export_summary["lowest_durability_slot"] = m2.group(2)
            m2 = re.search(r"broken items (\d+)", body)
            if m2:
                export_summary["broken"] = int(m2.group(1))
            continue
        kv = split_kv(s)
        if kv:
            flags[kv[0]] = parse_value(kv[1])
        else:
            ctx.unmatched("equipment", s)

    gear = [x for x in slots if x["slot_name"] not in _NON_GEAR_SLOTS]
    equipped = [x for x in gear if x["item"] is not None and not is_missing(x["item"])]
    ilvls = [x["ilvl"] for x in equipped
             if x["slot_name"] not in _NOT_COUNTED_IN_ILVL and x.get("ilvl") is not None]
    with_dur = [x for x in equipped if x.get("durability")]
    lowest = min(with_dur, key=lambda x: x["durability"]["pct"], default=None)
    computed = {
        "total_slots": len(gear),
        "equipped": len(equipped),
        "empty": sum(1 for x in gear if x["empty"]),
        "empty_slot_names": [x["slot_name"] for x in gear if x["empty"]],
        "avg_ilvl": round(sum(ilvls) / len(ilvls), 1) if ilvls else None,
        "lowest_durability_pct": lowest["durability"]["pct"] if lowest else None,
        "lowest_durability_slot": lowest["slot_name"] if lowest else None,
        "broken": sum(1 for x in with_dur if x["durability"]["current"] == 0
                      and x["durability"]["max"] > 0),
    }
    if export_summary.get("equipped") is not None and export_summary["equipped"] != computed["equipped"]:
        ctx.warn("[equipment] le résumé de l'export et le décompte des emplacements divergent")
    return {"slots": slots, "flags": flags, "export_summary": export_summary, "computed": computed}


# --------------------------------------------------------------------------
# Sacs
# --------------------------------------------------------------------------

_BAG_HEAD_RE = re.compile(
    r'^### Bag (?P<id>-?\d+) \[(?P<token>[^\]]*)\] "(?P<name>[^"]*)"'
    r"(?: \| bag item: (?P<item>.+?) \((?P<item_id>\d+)\))?"
    r" \| size (?P<size>\d+) \| free (?P<free>\d+)"
)
_STACK_RE = re.compile(r"^\[(?P<slot>\d+)\] (?P<name>.+) \((?P<id>\d+)\) x(?P<n>\d+)(?: quality=(?P<q>\d+))?$")
_AGG_RE = re.compile(r"^- (?P<name>.+) \((?P<id>\d+)\) x(?P<n>\d+)$")


def _expand_ranges(text: str) -> list[int]:
    out: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            if a.isdigit() and b.isdigit():
                out.extend(range(int(a), int(b) + 1))
        elif part.isdigit():
            out.append(int(part))
    return out


def parse_bags(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"slots": None, "ammo": None, "items": [], "bags": []}
    cur: dict | None = None
    for line in lines:
        s = line.strip()
        if not s:
            continue
        m = _BAG_HEAD_RE.match(s)
        if m:
            cur = {
                "id": int(m.group("id")), "token": m.group("token"), "name": m.group("name"),
                "bag_item": ({"id": int(m.group("item_id")), "name": m.group("item")}
                             if m.group("item_id") else None),
                "size": int(m.group("size")), "free": int(m.group("free")),
                "stacks": [], "empty_slots": [],
            }
            out["bags"].append(cur)
            continue
        if cur is None:
            m = re.match(r"^slots: (\d+) free / (\d+) total \((\d+) used\)", s)
            if m:
                out["slots"] = {"free": int(m.group(1)), "total": int(m.group(2)),
                                "used": int(m.group(3))}
                continue
            m = _AGG_RE.match(s)
            if m:
                out["items"].append({"id": int(m.group("id")), "name": m.group("name"),
                                     "count": int(m.group("n"))})
                continue
            if s.startswith("ammo:"):
                out["ammo"] = s[5:].strip()
                continue
            if s.startswith("items (") or s.startswith("bag ids scanned"):
                continue
            ctx.unmatched("bags", s)
            continue
        m = _STACK_RE.match(s)
        if m:
            cur["stacks"].append({
                "slot": int(m.group("slot")), "id": int(m.group("id")),
                "name": m.group("name"), "count": int(m.group("n")),
                "quality": int(m.group("q")) if m.group("q") else None,
            })
            continue
        m = re.match(r"^empty slots \((\d+)\): (.*)$", s)
        if m:
            cur["empty_slots"] = _expand_ranges(m.group(2))
            continue
        ctx.unmatched("bags", s)
    # Contrôle de cohérence : les totaux agrégés doivent égaler la somme des piles.
    totals: dict[int, int] = {}
    for b in out["bags"]:
        if b["id"] == -1:
            continue
        for st in b["stacks"]:
            totals[st["id"]] = totals.get(st["id"], 0) + st["count"]
    for it in out["items"]:
        if totals.get(it["id"], it["count"]) != it["count"]:
            ctx.warn(f"[bags] total de {it['name']} incohérent avec le détail des sacs")
    return out


# --------------------------------------------------------------------------
# Banque (format des instantanés encore inconnu : brut conservé)
# --------------------------------------------------------------------------

def parse_bank(lines: list[str], ctx: _Ctx) -> Any:
    body = [l.strip() for l in lines if l.strip()]
    for s in body:
        kv = split_kv(s)
        if kv and kv[0] == "bank":
            val = parse_value(kv[1])
            if is_missing(val):
                return val
    if body:
        ctx.warn("[bank] instantané présent : format non encore analysé, texte brut conservé")
    return {"raw_lines": body}


# --------------------------------------------------------------------------
# Quêtes
# --------------------------------------------------------------------------

_ZONE_RE = re.compile(r"^#### (?P<name>.+) \((?P<n>\d+) quests?[^)]*\)$")
_QUEST_RE = re.compile(
    r"^- (?P<title>.+) \((?P<id>\d+)\) \| level (?P<level>\d+) \| (?P<status>.+?) \| "
    r"IsComplete=(?P<complete>\w+) ReadyForTurnIn=(?P<ready>\w+)$"
)
_OBJ_RE = re.compile(r"^- \[(?P<done>[ xX])\] (?P<text>.*) \((?P<cur>\d+)/(?P<max>\d+)\)$")


def parse_quests(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {
        "log": [], "slots": None, "log_coverage": None,
        "completed_ids": [], "completed_declared": None,
        "completed_coverage": None, "title_lookup": [],
    }
    zone: dict | None = None
    quest: dict | None = None
    mode = "log"
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s == "### Quest log":
            mode = "log"
            continue
        if s == "### Completed quests":
            mode = "completed"
            continue
        if mode == "ids":
            if s.startswith("title lookup"):
                mode = "titles"
                out["title_lookup"].append(s)
            elif re.fullmatch(r"[\d,\s]+", s):
                out["completed_ids"].extend(int(x) for x in s.split(",") if x.strip())
            else:
                mode = "completed"
        if mode == "titles":
            if s not in out["title_lookup"]:
                # Format des titres connus non documenté : conservé brut.
                out["title_lookup"].append(s)
            continue
        if mode == "completed" and s.startswith("completed ids"):
            mode = "ids"
            continue
        if mode == "completed":
            m = re.match(r"^completed quests: (\d+) ids", s)
            if m:
                out["completed_declared"] = int(m.group(1))
            elif s.startswith("completed coverage:"):
                out["completed_coverage"] = s.split(":", 1)[1].strip()
            elif s.startswith("title lookup"):
                mode = "titles"
                out["title_lookup"].append(s)
            else:
                ctx.unmatched("quests", s)
            continue
        if mode != "log":
            continue
        m = re.match(r"^quest slots: (\d+) used / (\d+) max(?: \((\d+) log entries)?", s)
        if m:
            out["slots"] = {"used": int(m.group(1)), "max": int(m.group(2)),
                            "log_entries": int(m.group(3)) if m.group(3) else None}
            continue
        if s.startswith("log coverage:"):
            out["log_coverage"] = s.split(":", 1)[1].strip()
            continue
        m = _ZONE_RE.match(s)
        if m:
            zone = {"zone": m.group("name"), "quests": []}
            out["log"].append(zone)
            quest = None
            continue
        m = _QUEST_RE.match(s)
        if m and zone is not None:
            quest = {
                "id": int(m.group("id")), "title": m.group("title"),
                "level": int(m.group("level")), "status": m.group("status"),
                "complete": m.group("complete") == "yes",
                "ready_to_turn_in": m.group("ready") == "yes",
                "objectives": [],
            }
            zone["quests"].append(quest)
            continue
        if quest is not None:
            m = _OBJ_RE.match(s)
            if m:
                quest["objectives"].append({
                    "done": m.group("done").lower() == "x", "text": m.group("text"),
                    "current": int(m.group("cur")), "max": int(m.group("max")),
                })
                continue
            if s.startswith("objectives:"):
                quest["objectives"] = parse_value(s.split(":", 1)[1])
                continue
        ctx.unmatched("quests", s)
    declared = out["completed_declared"]
    if declared is not None and declared != len(out["completed_ids"]):
        ctx.warn(f"[quests] {declared} quêtes terminées annoncées, {len(out['completed_ids'])} lues"
                 " (export tronqué ?)")
    return out


# --------------------------------------------------------------------------
# Talents
# --------------------------------------------------------------------------

def parse_talents(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"active_spec_group": None, "config": None, "points": None,
                           "trees": [], "purchased": []}
    for line in lines:
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^active spec group: (\d+)", s)
        if m:
            out["active_spec_group"] = int(m.group(1))
            continue
        m = re.match(r"^config: (?P<n>.+?) \(config ID (?P<id>\d+), type (?P<t>\d+), trees \{(?P<trees>[\d, ]*)\}\)$", s)
        if m:
            out["config"] = {"name": m.group("n"), "id": int(m.group("id")), "type": int(m.group("t")),
                             "trees": [int(x) for x in re.findall(r"\d+", m.group("trees"))]}
            continue
        m = re.match(r"^uncommitted staged changes: (true|false)", s)
        if m:
            out["staged_changes"] = m.group(1) == "true"
            continue
        m = re.match(r"^points: (\d+) spent / (\d+) available", s)
        if m:
            out["points"] = {"spent": int(m.group(1)), "available": int(m.group(2))}
            continue
        m = re.match(r"^tree (\d+) currency \{(.*)\}$", s)
        if m:
            cur = {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", m.group(2))}
            out["trees"].append({"tree_id": int(m.group(1)), "currency": cur})
            continue
        m = re.match(r"^tree (\d+): (\d+) nodes read \((\d+) ok, (\d+) unreadable\)", s)
        if m:
            for t in out["trees"]:
                if t["tree_id"] == int(m.group(1)):
                    t.update(nodes=int(m.group(2)), unreadable=int(m.group(4)))
            continue
        m = re.match(r"^node (\d+) rank (\d+)/(\d+): (.+?) \(spellID (\d+)\)(?: \[entry (\d+)\])?$", s)
        if m:
            out["purchased"].append({
                "node_id": int(m.group(1)), "rank": int(m.group(2)), "max_rank": int(m.group(3)),
                "name": m.group(4), "spell_id": int(m.group(5)),
                "entry_id": int(m.group(6)) if m.group(6) else None,
            })
            continue
        if s.startswith("purchased talents:"):
            continue
        ctx.unmatched("talents", s)
    return out


# --------------------------------------------------------------------------
# Sorts
# --------------------------------------------------------------------------

_SPELL_GROUP_RE = re.compile(r"^### (?P<name>.+?)(?: \(skill line (?P<line>\d+), (?P<n>\d+) listed\))?$")
_SPELL_ENTRY_RE = re.compile(r"^(?P<name>.+)\((?P<attrs>[^()]*)\)$")


def _parse_spell_entries(text: str, ctx: _Ctx) -> list[dict]:
    text = text.strip().rstrip(",")
    if not text:
        return []
    parts = re.split(r"\),\s*", text)
    entries = []
    for i, part in enumerate(parts):
        part = part.strip()
        if not part:
            continue
        if not part.endswith(")"):
            part += ")"
        m = _SPELL_ENTRY_RE.match(part)
        if not m:
            ctx.unmatched("spells", part)
            continue
        entry: dict[str, Any] = {"name": m.group("name").strip(), "id": None, "rank": None,
                                 "passive": False, "tags": []}
        for a in (x.strip() for x in m.group("attrs").split(",")):
            if a.startswith("id=") and a[3:].isdigit():
                entry["id"] = int(a[3:])
            elif a == "passive":
                entry["passive"] = True
            elif re.match(r"^Rang \d+$", a):
                entry["rank"] = int(a.split()[1])
            elif a:
                entry["tags"].append(a)
        if entry["id"] is None:
            ctx.unmatched("spells", part)
            continue
        entries.append(entry)
    return entries


def parse_spells(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"declared": {}, "groups": [], "not_yet_learned": None}
    group: dict | None = None
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf
        if group is not None:
            group["spells"] = _parse_spell_entries(" ".join(buf), ctx)
        buf = []

    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith("### "):
            flush()
            m = _SPELL_GROUP_RE.match(s)
            group = {"name": m.group("name") if m else s[4:],
                     "skill_line": int(m.group("line")) if m and m.group("line") else None,
                     "declared": int(m.group("n")) if m and m.group("n") else None,
                     "spells": []}
            out["groups"].append(group)
            continue
        if group is None:
            m = re.match(r"^skill lines: (\d+) reported, spells listed: (\d+)", s)
            if m:
                out["declared"] = {"skill_lines": int(m.group(1)), "spells": int(m.group(2))}
            continue
        if s.startswith("not yet learned:"):
            flush()
            group = None
            out["not_yet_learned"] = s.split(":", 1)[1].strip()
            continue
        buf.append(s)
    flush()
    total = sum(len(g["spells"]) for g in out["groups"])
    out["total"] = total
    if out["declared"].get("spells") not in (None, total):
        ctx.warn(f"[spells] {out['declared']['spells']} sorts annoncés, {total} lus")
    return out


# --------------------------------------------------------------------------
# Compétences et métiers
# --------------------------------------------------------------------------

_SKILL_GROUP_RE = re.compile(r"^### (?P<name>.+) \[id (?P<id>\d+)\]$")
_SKILL_RE = re.compile(
    r"^- (?P<name>.+?) (?P<cur>\d+)/(?P<max>\d+) \[id (?P<id>\d+) cat (?P<cat>\d+)"
    r"(?: parent (?P<parent>\d+))?\]$"
)
SKILL_GROUP_IDS = {7: "class", 11: "professions", 9: "secondary", 6: "weapons",
                   8: "armor", 10: "languages"}


def parse_skills(lines: list[str], ctx: _Ctx) -> dict:
    groups: list[dict] = []
    group: dict | None = None
    declared = None
    for line in lines:
        s = line.strip()
        if not s:
            continue
        m = _SKILL_GROUP_RE.match(s)
        if m:
            group = {"id": int(m.group("id")), "name": m.group("name"), "skills": []}
            groups.append(group)
            continue
        m = _SKILL_RE.match(s)
        if m and group is not None:
            group["skills"].append({
                "id": int(m.group("id")), "name": m.group("name"),
                "rank": int(m.group("cur")), "max": int(m.group("max")),
                "cat": int(m.group("cat")),
                "parent": int(m.group("parent")) if m.group("parent") else None,
            })
            continue
        m = re.match(r"^skill lines reported: (\d+)", s)
        if m:
            declared = int(m.group(1))
            continue
        if s.startswith("coverage:") or s.startswith("defense modifier"):
            continue
        ctx.unmatched("skills", s)

    # Les lignes de compétence apparaissent en double (compétence + « parent »).
    all_skills = [sk for g in groups for sk in g["skills"]]
    parent_keys = {(sk["id"], sk["name"]) for sk in all_skills}
    for g in groups:
        g["skills"] = [
            sk for sk in g["skills"]
            if not (sk["parent"] and (sk["parent"], sk["name"]) in parent_keys)
        ]
    rows = len(all_skills) + len(groups)
    if declared is not None and declared != rows:
        ctx.warn(f"[skills] {declared} lignes annoncées, {rows} lues")

    by_kind = {SKILL_GROUP_IDS[g["id"]]: g["skills"] for g in groups if g["id"] in SKILL_GROUP_IDS}
    return {
        "groups": groups,
        "professions": by_kind.get("professions", []),
        "secondary": by_kind.get("secondary", []),
        "weapons": by_kind.get("weapons", []),
        "languages": by_kind.get("languages", []),
    }


# --------------------------------------------------------------------------
# Réputations
# --------------------------------------------------------------------------

_REP_GROUP_RE = re.compile(r"^### (?P<name>.+) \((?P<id>\d+)\)$")
_REP_RE = re.compile(
    r"^- (?P<name>.+) \((?P<id>\d+)\): standing=(?P<st>\d+) \((?P<label>.*?)\) "
    r"progress=(?P<p>-?\d+)/(?P<m>\d+) value=(?P<v>-?\d+) range=(?P<lo>-?\d+)\.\.(?P<hi>-?\d+)"
    r"(?P<rest>.*)$"
)


def parse_reputation(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"meta": {}, "groups": []}
    group: dict | None = None
    for line in lines:
        s = line.strip()
        if not s:
            continue
        m = _REP_GROUP_RE.match(s)
        if m:
            group = {"name": m.group("name"), "id": int(m.group("id")), "factions": []}
            out["groups"].append(group)
            continue
        m = _REP_RE.match(s)
        if m and group is not None:
            rest = m.group("rest")
            flags = {k: v == "yes" for k, v in re.findall(r"(watched|atWar|active|accountWide)=(yes|no)", rest)}
            group["factions"].append({
                "id": int(m.group("id")), "name": m.group("name"),
                "standing": int(m.group("st")), "standing_label": m.group("label"),
                "progress": int(m.group("p")), "progress_max": int(m.group("m")),
                "value": int(m.group("v")), "range": [int(m.group("lo")), int(m.group("hi"))],
                **flags,
            })
            continue
        kv = split_kv(s)
        if kv:
            out["meta"][kv[0]] = parse_value(kv[1])
        else:
            ctx.unmatched("reputation", s)
    return out


# --------------------------------------------------------------------------
# Barres d'action, bêtes, monnaies (analyse générique)
# --------------------------------------------------------------------------

_SLOT_ACTION_RE = re.compile(r"^slot (\d+): \[(\w+)\] (.+) \((\w+) (\d+)\)$")


def parse_actionbars(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"slots": [], "meta": {}}
    for line in lines:
        s = line.strip()
        if not s or s.startswith("-- ") or s.startswith("### ") or s.startswith("note:"):
            continue
        m = _SLOT_ACTION_RE.match(s)
        if m:
            out["slots"].append({"slot": int(m.group(1)), "kind": m.group(2), "name": m.group(3),
                                 "id_kind": m.group(4), "id": int(m.group(5))})
            continue
        kv = split_kv(s)
        if kv:
            out["meta"][kv[0]] = parse_value(kv[1])
        else:
            ctx.unmatched("actionbars", s)
    return out


def parse_generic(lines: list[str], ctx: _Ctx, section: str) -> dict:
    """Sections simples (pet, currency…) : groupes ### / -- et paires clé: valeur."""
    out: dict[str, Any] = {}
    group = ""
    raw_items: list[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith("###") or s.startswith("-- "):
            group = s.lstrip("#- ").strip()
            continue
        if s.startswith("- "):
            raw_items.append(s[2:])
            continue
        kv = split_kv(s)
        if kv:
            out.setdefault(group or "_", {})[kv[0]] = parse_value(kv[1])
        else:
            ctx.unmatched(section, s)
    if raw_items:
        out["_items_raw"] = raw_items
    return out


# --------------------------------------------------------------------------
# Auras
# --------------------------------------------------------------------------

_AURA_RE = re.compile(
    r"^- (?P<name>.+) \((?P<id>\d+)\) \| (?P<left>.+?) left of (?P<total>.+?) \| "
    r"source=(?P<source>.*?) \| dispel=(?P<dispel>.*)$"
)


def _duration_seconds(text: str) -> int | None:
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    parts = re.findall(r"(\d+)\s*([dhms])", text)
    return sum(int(n) * units[u] for n, u in parts) if parts else None


def parse_auras(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"buffs": None, "debuffs": None, "pet_auras": None}
    key = None
    for line in lines:
        s = line.strip()
        if not s or s.startswith("("):
            continue
        if s.startswith("### "):
            title = s[4:]
            if title.startswith("Player buffs"):
                key = "buffs"
            elif title.startswith("Player debuffs"):
                key = "debuffs"
            elif title.startswith("Pet auras"):
                key = "pet_auras"
            else:
                key = None
                ctx.unmatched("auras", s)
                continue
            _, _, tail = title.partition("): ") if "): " in title else title.partition(": ")
            tag = parse_tag(tail)
            out[key] = tag if tag else []
            continue
        m = _AURA_RE.match(s)
        if m and key and isinstance(out[key], list):
            out[key].append({
                "id": int(m.group("id")), "name": m.group("name"),
                "remaining": m.group("left"), "remaining_seconds": _duration_seconds(m.group("left")),
                "total_seconds": _duration_seconds(m.group("total")),
                "source": m.group("source"), "dispel": m.group("dispel"),
            })
            continue
        ctx.unmatched("auras", s)
    return out


# --------------------------------------------------------------------------
# Points de vol (instantané périmé)
# --------------------------------------------------------------------------

_FLIGHT_RE = re.compile(r"^- (?P<name>.+) \((?P<id>\d+)\) \[(?P<state>\w+)\]$")
_STALE_RE = re.compile(r"\[stale snapshot captured (?P<ts>[\d\- :]+) \(client local\)")


def parse_flightpaths(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"stale": False, "captured": None, "zones": [], "status": None}
    zone: dict | None = None
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith("flight paths:"):
            val = s.split(":", 1)[1].strip()
            tag = parse_tag(val)
            if tag:
                out["status"] = tag
            m = _STALE_RE.search(val)
            if m:
                out["stale"] = True
                out["captured"] = m.group("ts").strip()
            elif val.startswith("[stale"):
                out["stale"] = True
            continue
        if s.startswith("### "):
            m = re.match(r"^### (?P<name>.+?) \(taxi mapID (?P<map>\d+)\)(?:, captured (?P<ts>[\d\- :]+))?", s)
            zone = {"name": m.group("name") if m else s[4:],
                    "map_id": int(m.group("map")) if m else None,
                    "captured": m.group("ts").strip() if m and m.group("ts") else None,
                    "points": []}
            out["zones"].append(zone)
            continue
        m = _FLIGHT_RE.match(s)
        if m and zone is not None:
            zone["points"].append({"id": int(m.group("id")), "name": m.group("name"),
                                   "state": m.group("state")})
            continue
        if s.startswith("known flight points:") or s.startswith("not yet discovered:"):
            continue
        ctx.unmatched("flightpaths", s)
    return out


# --------------------------------------------------------------------------
# Addons
# --------------------------------------------------------------------------

def parse_addons(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"summary": None, "running": []}
    for line in lines:
        s = line.strip()
        if not s or s.startswith("### "):
            continue
        if s.startswith("installed:"):
            out["summary"] = s
            continue
        if s.startswith("- "):
            parts = [p.strip() for p in s[2:].split(" | ")]
            entry: dict[str, Any] = {"name": parts[0], "title": None, "version": None, "flags": []}
            for p in parts[1:]:
                if p.startswith('"') and p.endswith('"'):
                    entry["title"] = p.strip('"')
                elif re.match(r"^v\d", p):
                    entry["version"] = p
                elif p:
                    entry["flags"].append(p)
            out["running"].append(entry)
            continue
        ctx.unmatched("addons", s)
    return out


# --------------------------------------------------------------------------
# Couverture
# --------------------------------------------------------------------------

_COV_ROW_RE = re.compile(r"^- (\w+): (\d+)/(\d+)/(\d+)/(\d+)/(\d+)/(\d+)$")


def parse_coverage(lines: list[str], ctx: _Ctx) -> dict:
    out: dict[str, Any] = {"sections": {}, "unread": [], "unknowable": [], "needs_action": []}
    block = "sections"
    names = ("ok", "empty", "not_collected", "unsupported", "restricted", "error")
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith("Per-section"):
            block = "sections"
            continue
        if s.startswith("Unread values"):
            block = "unread"
            continue
        if s.startswith("Unknowable"):
            block = "unknowable"
            continue
        if s.startswith("Needs a player action"):
            block = "needs_action"
            continue
        m = _COV_ROW_RE.match(s)
        if m:
            out["sections"][m.group(1)] = dict(zip(names, (int(x) for x in m.groups()[1:])))
            continue
        if s.startswith("- "):
            out[block if block != "sections" else "unread"].append(s[2:])
    return out


# --------------------------------------------------------------------------
# Point d'entrée
# --------------------------------------------------------------------------

_PARSERS = {
    "character": parse_character, "equipment": parse_equipment, "bags": parse_bags,
    "bank": parse_bank, "quests": parse_quests, "talents": parse_talents,
    "spells": parse_spells, "actionbars": parse_actionbars, "skills": parse_skills,
    "reputation": parse_reputation, "auras": parse_auras, "flightpaths": parse_flightpaths,
    "addons": parse_addons, "coverage": parse_coverage,
}
_GENERIC = ("pet", "currency")


def parse_export(text: str) -> dict:
    """Analyse un export complet. Lève ExportError si l'export est inutilisable."""
    if not isinstance(text, str) or not text.strip():
        raise ExportError("Le champ est vide : collez l'export complet de l'addon.")
    text = text.lstrip("\ufeff")
    header, sections, covs, complete = _split_sections(text)
    meta = _parse_header(header)
    if meta["addon_version"] is None and "character" not in sections:
        raise ExportError(
            "Ce texte ne ressemble pas à un export ForeverCharacterExport "
            "(en-tête et section « character » introuvables)."
        )
    if "character" not in sections:
        raise ExportError("Section « character » introuvable : export incomplet ou tronqué.")

    ctx = _Ctx()
    result: dict[str, Any] = {"parser_version": PARSER_VERSION, "meta": meta}
    result["meta"]["complete"] = complete
    if not complete:
        ctx.warn("L'export ne se termine pas par « # end » : collage tronqué ? "
                 "Les sections manquantes ne seront pas mises à jour.")
    if meta["addon_version"] is None:
        ctx.warn("Version de l'addon illisible : analyse en mode tolérant.")

    unknown: dict[str, list[str]] = {}
    for name, lines in sections.items():
        try:
            if name in _PARSERS:
                result[name] = _PARSERS[name](lines, ctx)
            elif name in _GENERIC:
                result[name] = parse_generic(lines, ctx, name)
            else:
                unknown[name] = lines
                ctx.warn(f"Section inconnue ignorée : {name}")
        except Exception as exc:  # noqa: BLE001 - une section ne doit jamais tout casser
            ctx.warn(f"[{name}] erreur d'analyse ({type(exc).__name__}) : section conservée brute")
            result[name] = {"error": type(exc).__name__, "raw_lines": lines}
    result["sections_meta"] = {n: _parse_counts(c) for n, c in covs.items() if c}
    result["unknown_sections"] = unknown
    result["missing_sections"] = [n for n in EXPECTED_SECTIONS if n not in sections]

    ident = result["character"]["identity"] if isinstance(result.get("character"), dict) \
        and "identity" in result["character"] else {}
    missing_fields = [k for k in ("name", "realm_normalized", "level") if not ident.get(k)]
    if not (ident.get("class") and ident.get("race")):
        missing_fields.append("class/race")
    if missing_fields:
        raise ExportError("Export illisible : champs obligatoires absents (" + ", ".join(missing_fields) + ").")

    # Cohérence : version de l'addon annoncée vs section addons.
    for a in result.get("addons", {}).get("running", []) if isinstance(result.get("addons"), dict) else []:
        if a["name"] == "ForeverCharacterExport" and a["version"] and meta["addon_version"] \
                and a["version"].lstrip("v") != meta["addon_version"]:
            ctx.warn("Version de l'addon différente entre l'en-tête et la section addons.")
    result["warnings"] = ctx.finish()
    return result


def character_key(parsed: dict) -> tuple[str, str]:
    """Clé d'unicité d'un personnage : (nom, royaume normalisé)."""
    ident = parsed["character"]["identity"]
    return ident["name"], ident["realm_normalized"]


def summarize(parsed: dict) -> dict:
    """Ligne de résumé pour character_imports (courbes, listes, synthèse)."""
    ch = parsed["character"]
    ident = ch["identity"]
    played = ch["played"]["total"]
    eq = parsed.get("equipment", {}).get("computed", {}) if isinstance(parsed.get("equipment"), dict) else {}
    meta = parsed["meta"]
    return {
        "name": ident["name"], "realm": ident["realm"], "realm_normalized": ident["realm_normalized"],
        "class_token": ident["class"]["token"], "class_id": ident["class"]["id"],
        "race_token": ident["race"]["token"], "race_id": ident["race"]["id"],
        "faction": ident["faction"], "level": ident["level"], "locale": ident["locale"],
        "played_seconds": played["seconds"] if isinstance(played, dict) else None,
        "played_state": played["state"] if isinstance(played, dict) else None,
        "money_copper": ch["money_copper"],
        "avg_ilvl": eq.get("avg_ilvl"),
        "addon_version": meta["addon_version"], "game_version": meta["game_version"],
        "build": meta["build"], "captured": meta["captured"],
        "captured_epoch": meta["captured_epoch"], "complete": meta["complete"],
    }


# --------------------------------------------------------------------------
# Versions de l'addon
# --------------------------------------------------------------------------

def version_key(version: str | None) -> tuple | None:
    """'0.3.0' → ((0,3,0), 1) ; '0.2.0-beta' → ((0,2,0), 0) (préversion < version finale)."""
    if not version:
        return None
    m = re.match(r"^v?(\d+(?:\.\d+)*)(.*)$", version.strip())
    if not m:
        return None
    nums = tuple(int(x) for x in m.group(1).split("."))
    nums = nums + (0,) * (3 - len(nums)) if len(nums) < 3 else nums
    return nums, 0 if m.group(2).strip("-. ") else 1


def compare_versions(a: str, b: str) -> int | None:
    ka, kb = version_key(a), version_key(b)
    if ka is None or kb is None:
        return None
    return (ka > kb) - (ka < kb)


def check_addon_version(version: str | None, latest: str | None, minimum: str | None) -> dict:
    """Statut : ok | newer | outdated | too_old | unknown (comparaison numérique, pas textuelle)."""
    if version_key(version) is None:
        return {"status": "unknown", "version": version, "latest": latest, "minimum": minimum}
    if minimum and compare_versions(version, minimum) == -1:
        status = "too_old"
    elif latest and compare_versions(version, latest) == -1:
        status = "outdated"
    elif latest and compare_versions(version, latest) == 1:
        status = "newer"
    else:
        status = "ok"
    return {"status": status, "version": version, "latest": latest, "minimum": minimum}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage : python parser.py export.txt [--summary]", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as fh:
        text = fh.read()
    try:
        parsed = parse_export(text)
    except ExportError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    out = summarize(parsed) if "--summary" in argv else parsed
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
