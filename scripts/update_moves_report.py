#!/usr/bin/env python3
"""Generate a review report for Pokemon move-list additions.

The script reads the public Google Sheet CSV export for the "Pokemon Data" tab,
fetches Bulbapedia raw learnset pages for Generations VI-IX, and reports moves
present on Bulbapedia but missing from columns AX:CB in the sheet.
"""

from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path


SHEET_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1TCYTKnRSD2HDOqAG2Ja5i3c07a_XQ13M9hmY7S3OyjQ/"
    "gviz/tq?tqx=out:csv&sheet=Pokemon%20Data"
)
WEATHER_DOC_TXT_URL = (
    "https://docs.google.com/document/d/"
    "1UMGEj4_4RpL8vEZukPp89AM3NfgaEIRUo2LBkY-N5bY/export?format=txt"
)
RULES_DOC_TXT_URL = (
    "https://docs.google.com/document/d/"
    "1yHH8tDqgX8fLVyMg_jNokZa2G5e6yNeShNbZIILo8iY/export?format=txt"
)

GENERATIONS = {
    "VI": "6",
    "VII": "7",
    "VIII": "8",
    "IX": "9",
}

MOVE_COLUMNS = {
    "tm": "TM Moves",
    "tutor": "Tutor Moves",
    "egg": "Egg Moves",
}

LEVEL_COLUMNS = [f"Level Up Move {i}" for i in range(1, 29)]

RAW_BASE = "https://bulbapedia.bulbagarden.net/w/index.php"
WIKI_BASE = "https://bulbapedia.bulbagarden.net/wiki"
POKEMON_TYPES = {
    "normal",
    "fire",
    "water",
    "electric",
    "grass",
    "ice",
    "fighting",
    "poison",
    "ground",
    "flying",
    "psychic",
    "bug",
    "rock",
    "ghost",
    "dragon",
    "dark",
    "steel",
    "fairy",
    "???",
}
MOVE_CATEGORIES = {"physical", "special", "status"}


@dataclass
class PokemonRow:
    row_number: int
    name: str
    values: dict[str, str]


@dataclass
class PageSpec:
    sheet_name: str
    page_name: str
    wanted_forms: set[str] = field(default_factory=set)
    note: str = ""
    strict_forms: bool = False


@dataclass
class SourceMove:
    category: str
    move: str
    level: str = ""
    generation: str = ""
    source_url: str = ""
    source_label: str = ""
    form_context: str = ""


@dataclass
class PokemonDiff:
    row_number: int
    name: str
    page_name: str
    sources: list[str] = field(default_factory=list)
    additions: dict[str, list[str]] = field(default_factory=dict)
    unresolved: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


FORM_SPECS: dict[str, tuple[str, set[str], str]] = {
    "Darmanitan Z": ("Darmanitan", {"Zen Mode"}, "Darmanitan Zen Mode"),
    "G Darmanitan": ("Darmanitan", {"Galarian Darmanitan"}, "Galarian Darmanitan"),
    "G Darmanitan Z": (
        "Darmanitan",
        {"Galarian Darmanitan Zen Mode", "Zen Mode Galarian Darmanitan"},
        "Galarian Darmanitan Zen Mode",
    ),
    "Deoxys N": ("Deoxys", {"Deoxys", "Normal Forme"}, "Deoxys Normal Forme"),
    "Deoxys A": ("Deoxys", {"Attack Forme"}, "Deoxys Attack Forme"),
    "Deoxys D": ("Deoxys", {"Defense Forme"}, "Deoxys Defense Forme"),
    "Deoxys S": ("Deoxys", {"Speed Forme"}, "Deoxys Speed Forme"),
    "Giratina O": ("Giratina", {"Origin Forme"}, "Giratina Origin Forme"),
    "Gourgeist A": ("Gourgeist", {"Average Size"}, "Gourgeist Average Size"),
    "Gourgeist L": ("Gourgeist", {"Large Size"}, "Gourgeist Large Size"),
    "Gourgeist Sm": ("Gourgeist", {"Small Size"}, "Gourgeist Small Size"),
    "Gourgeist Su": ("Gourgeist", {"Super Size"}, "Gourgeist Super Size"),
    "Pumpkaboo A": ("Pumpkaboo", {"Average Size"}, "Pumpkaboo Average Size"),
    "Pumpkaboo L": ("Pumpkaboo", {"Large Size"}, "Pumpkaboo Large Size"),
    "Pumpkaboo Sm": ("Pumpkaboo", {"Small Size"}, "Pumpkaboo Small Size"),
    "Pumpkaboo Su": ("Pumpkaboo", {"Super Size"}, "Pumpkaboo Super Size"),
    "Hoopa C": ("Hoopa", {"Hoopa Confined"}, "Hoopa Confined"),
    "Hoopa U": ("Hoopa", {"Hoopa Unbound"}, "Hoopa Unbound"),
    "Kyurem R": ("Kyurem", {"White Kyurem"}, "Kyurem alternate form"),
    "Kyurem Z": ("Kyurem", {"Black Kyurem"}, "Kyurem alternate form"),
    "Landorus I": ("Landorus", {"Incarnate Forme"}, "Landorus Incarnate Forme"),
    "Landorus T": ("Landorus", {"Therian Forme"}, "Landorus Therian Forme"),
    "Meloetta A": ("Meloetta", {"Aria Forme"}, "Meloetta Aria Forme"),
    "Meloetta P": ("Meloetta", {"Pirouette Forme"}, "Meloetta Pirouette Forme"),
    "Meowstic M": ("Meowstic", {"Male"}, "Meowstic male"),
    "Meowstic F": ("Meowstic", {"Female"}, "Meowstic female"),
    "Rotom N": ("Rotom", {"Rotom"}, "Rotom normal form"),
    "Rotom Fa": ("Rotom", {"Fan Rotom"}, "Fan Rotom"),
    "Rotom Fr": ("Rotom", {"Frost Rotom"}, "Frost Rotom"),
    "Rotom H": ("Rotom", {"Heat Rotom"}, "Heat Rotom"),
    "Rotom M": ("Rotom", {"Mow Rotom"}, "Mow Rotom"),
    "Rotom W": ("Rotom", {"Wash Rotom"}, "Wash Rotom"),
    "Shaymin L": ("Shaymin", {"Land Forme"}, "Shaymin Land Forme"),
    "Shaymin S": ("Shaymin", {"Sky Forme"}, "Shaymin Sky Forme"),
    "Thundurus I": ("Thundurus", {"Incarnate Forme"}, "Thundurus Incarnate Forme"),
    "Thundurus T": ("Thundurus", {"Therian Forme"}, "Thundurus Therian Forme"),
    "Tornadus I": ("Tornadus", {"Incarnate Forme"}, "Tornadus Incarnate Forme"),
    "Tornadus T": ("Tornadus", {"Therian Forme"}, "Tornadus Therian Forme"),
    "Wormadam P": ("Wormadam", {"Plant Cloak"}, "Wormadam Plant Cloak"),
    "Wormadam S": ("Wormadam", {"Sandy Cloak"}, "Wormadam Sandy Cloak"),
    "Wormadam T": ("Wormadam", {"Trash Cloak"}, "Wormadam Trash Cloak"),
    "Oricorio B": ("Oricorio", {"Baile Style"}, "Oricorio Baile Style"),
    "Oricorio Po": ("Oricorio", {"Pom-Pom Style"}, "Oricorio Pom-Pom Style"),
    "Oricorio Pa": ("Oricorio", {"Pa'u Style", "Pa’u Style"}, "Oricorio Pa'u Style"),
    "Oricorio S": ("Oricorio", {"Sensu Style"}, "Oricorio Sensu Style"),
    "Lycanroc Da": ("Lycanroc", {"Dawn Form"}, "Lycanroc Dawn Form"),
    "Lycanroc Du": ("Lycanroc", {"Dusk Form"}, "Lycanroc Dusk Form"),
    "Lycanroc N": ("Lycanroc", {"Midnight Form"}, "Lycanroc Midnight Form"),
    "Wishiwashi So": ("Wishiwashi", {"Solo Form"}, "Wishiwashi Solo Form"),
    "Wishiwashi Sc": ("Wishiwashi", {"School Form"}, "Wishiwashi School Form"),
    "Minior M": ("Minior", {"Meteor Form"}, "Minior Meteor Form"),
    "Minior C": ("Minior", {"Core Form"}, "Minior Core Form"),
    "Necrozma Du": ("Necrozma", {"Dusk Mane Necrozma"}, "Dusk Mane Necrozma"),
    "Necrozma Da": ("Necrozma", {"Dawn Wings Necrozma"}, "Dawn Wings Necrozma"),
    "Zygarde 10%": ("Zygarde", {"10% Forme"}, "Zygarde 10% Forme"),
    "Zygarde 10": ("Zygarde", {"10% Forme"}, "Zygarde 10% Forme"),
    "Zygarde 50": ("Zygarde", {"50% Forme"}, "Zygarde 50% Forme"),
    "Zygarde 50%": ("Zygarde", {"50% Forme"}, "Zygarde 50% Forme"),
    "Zygarde C": ("Zygarde", {"Complete Forme"}, "Zygarde Complete Forme"),
    "Zygarde 100": ("Zygarde", {"Complete Forme"}, "Zygarde Complete Forme"),
    "Zygarde 100%": ("Zygarde", {"Complete Forme"}, "Zygarde Complete Forme"),
    "Eiscue I": ("Eiscue", {"Ice Face"}, "Eiscue Ice Face"),
    "Eiscue N": ("Eiscue", {"Noice Face"}, "Eiscue Noice Face"),
    "Indeedee M": ("Indeedee", {"Male"}, "Indeedee male"),
    "Indeedee F": ("Indeedee", {"Female"}, "Indeedee female"),
    "Zacian H": ("Zacian", {"Hero of Many Battles"}, "Zacian Hero of Many Battles"),
    "Zacian C": ("Zacian", {"Crowned Sword"}, "Zacian Crowned Sword"),
    "Zamazenta H": ("Zamazenta", {"Hero of Many Battles"}, "Zamazenta Hero of Many Battles"),
    "Zamazenta C": ("Zamazenta", {"Crowned Shield"}, "Zamazenta Crowned Shield"),
    "Urshifu S": ("Urshifu", {"Single Strike Style"}, "Urshifu Single Strike Style"),
    "Urshifu R": ("Urshifu", {"Rapid Strike Style"}, "Urshifu Rapid Strike Style"),
    "Calyrex I": ("Calyrex", {"Ice Rider"}, "Calyrex Ice Rider"),
    "Calyrex S": ("Calyrex", {"Shadow Rider"}, "Calyrex Shadow Rider"),
    "Basculegion M": ("Basculegion", {"Male"}, "Basculegion male"),
    "Basculegion F": ("Basculegion", {"Female"}, "Basculegion female"),
    "Dialga O": ("Dialga", {"Origin Forme"}, "Dialga Origin Forme"),
    "Palkia O": ("Palkia", {"Origin Forme"}, "Palkia Origin Forme"),
    "Enamorus I": ("Enamorus", {"Incarnate Forme"}, "Enamorus Incarnate Forme"),
    "Enamorus T": ("Enamorus", {"Therian Forme"}, "Enamorus Therian Forme"),
    "Oinkologne M": ("Oinkologne", {"Male"}, "Oinkologne male"),
    "Oinkologne F": ("Oinkologne", {"Female"}, "Oinkologne female"),
    "Palafin Z": ("Palafin", {"Zero Form"}, "Palafin Zero Form"),
    "Palafin H": ("Palafin", {"Hero Form"}, "Palafin Hero Form"),
    "P Tauros": (
        "Tauros",
        {"Paldean Tauros (Combat Breed)"},
        "Paldean Tauros Combat Breed",
    ),
    "P Tauros C": (
        "Tauros",
        {"Paldean Tauros (Combat Breed)"},
        "Paldean Tauros Combat Breed",
    ),
    "P Tauros A": (
        "Tauros",
        {"Paldean Tauros (Aqua Breed)"},
        "Paldean Tauros Aqua Breed",
    ),
    "P Tauros B": (
        "Tauros",
        {"Paldean Tauros (Blaze Breed)"},
        "Paldean Tauros Blaze Breed",
    ),
    "Terapagos N": ("Terapagos", {"Normal Form"}, "Terapagos Normal Form"),
    "Terapagos T": ("Terapagos", {"Terastal Form"}, "Terapagos Terastal Form"),
    "Terapagos S": ("Terapagos", {"Stellar Form"}, "Terapagos Stellar Form"),
}

REGIONAL_PREFIXES = {
    "A ": "Alolan",
    "G ": "Galarian",
    "H ": "Hisuian",
    "P ": "Paldean",
}

NAME_FIXES = {
    "Flabebe": "Flabébé",
    "Ho Oh": "Ho-Oh",
    "Mime Jr": "Mime Jr.",
    "Mr Mime": "Mr. Mime",
    "Mr Rime": "Mr. Rime",
    "Nidoran F": "Nidoran♀",
    "Nidoran M": "Nidoran♂",
    "Porygon 2": "Porygon2",
    "Porygon Z": "Porygon-Z",
    "Type Null": "Type: Null",
    "Farfetchd": "Farfetch'd",
    "Sirfetchd": "Sirfetch'd",
    "Jangmoo": "Jangmo-o",
    "Jangmo o": "Jangmo-o",
    "Hakamoo": "Hakamo-o",
    "Hakamo o": "Hakamo-o",
    "Kommoo": "Kommo-o",
    "Kommo o": "Kommo-o",
    "Ting Lu": "Ting-Lu",
    "Chien Pao": "Chien-Pao",
    "Wo Chien": "Wo-Chien",
    "Chi Yu": "Chi-Yu",
}

DOC_NAME_FIXES = {
    "Honege": "Honedge",
    "Iron Hand": "Iron Hands",
    "Ion Boulder": "Iron Boulder",
}

VERSATILE_EXCEPTIONS = {
    "Ditto",
    "Smeargle",
    "Beldum",
    "Tynamo",
    "Magikarp",
    "Wynaut",
    "Wobbuffet",
    "Unown",
    "Cosmog",
    "Cosmoem",
}

VERSATILE_EXCLUDED_MOVES = {"Water Pledge", "Fire Pledge", "Grass Pledge"}


def normalize_move(value: str) -> str:
    value = re.sub(r"\{\{[^{}|]+\|([^{}|]+).*?\}\}", r"\1", value)
    value = re.sub(r"\[\[(?:[^|\]]+\|)?([^\]]+)\]\]", r"\1", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = value.replace("’", "'").replace("–", "-").replace("—", "-")
    value = value.replace("&amp;", "&")
    value = re.sub(r"\s+", " ", value).strip()
    value = re.sub(r"\s+\([^)]*\)$", "", value).strip()
    return value


def plain_key(value: str) -> str:
    value = normalize_move(value)
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace("♀", " f").replace("♂", " m")
    value = value.replace("'", "")
    value = re.sub(r"[^A-Za-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip().casefold()


def pokemon_name_key(value: str) -> str:
    value = DOC_NAME_FIXES.get(value.strip(), value.strip())
    key = plain_key(value)
    remove_words = {"breed", "form", "forme", "style", "size", "cloak"}
    words = [word for word in key.split() if word not in remove_words]
    return " ".join(words)


def move_key(value: str) -> str:
    value = re.sub(r"^\s*\d+\s*-\s*", "", value)
    value = re.sub(r"^(?:Evo\.?|Rem\.?\*?|Remembrance)\s*-\s*", "", value, flags=re.I)
    return normalize_move(value).casefold()


def split_moves_cell(value: str) -> set[str]:
    if not value or value.strip() in {"-", "None"}:
        return set()
    return {move_key(part) for part in value.split(",") if move_key(part)}


def split_tutor_cell(value: str) -> tuple[set[str], list[str]]:
    regular: set[str] = set()
    natural: list[str] = []
    if not value or value.strip() in {"-", "None"}:
        return regular, natural
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        is_natural = "(N)" in part
        cleaned = normalize_move(part.replace("(N)", ""))
        if not cleaned:
            continue
        if is_natural:
            natural.append(cleaned)
        else:
            regular.add(move_key(cleaned))
    return regular, natural


def load_sheet(csv_path: Path) -> tuple[list[str], list[PokemonRow]]:
    with csv_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    if not rows:
        raise ValueError(f"{csv_path} is empty")

    seen: collections.Counter[str] = collections.Counter()
    headers: list[str] = []
    for index, raw in enumerate(rows[0]):
        header = raw.strip() or f"blank_{index + 1}"
        if index == 1:
            header = "HP"
        seen[header] += 1
        headers.append(header if seen[header] == 1 else f"{header}_{seen[header]}")

    pokemon_rows: list[PokemonRow] = []
    for row_number, raw_row in enumerate(rows[1:], start=2):
        raw_row = raw_row + [""] * (len(headers) - len(raw_row))
        values = {headers[i]: raw_row[i].strip() for i in range(len(headers))}
        name = values.get("Pokemon:", "")
        if not name or name == "MEGAS":
            continue
        if name.startswith("Mega ") or name.startswith("Primal "):
            continue
        pokemon_rows.append(PokemonRow(row_number, name, values))
    return headers, pokemon_rows


def download(url: str, cache_path: Path, delay: float) -> str:
    if cache_path.exists():
        cached = cache_path.read_text(encoding="utf-8")
        if not (
            cached.startswith("__URL_ERROR__")
            or cached.startswith("__HTTP_ERROR__:5")
        ):
            return cached
        cache_path.unlink()
    if delay:
        time.sleep(delay)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "aetherdex-move-update-report/1.0 "
                "(contact: local spreadsheet maintenance)"
            )
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        text = f"__HTTP_ERROR__:{exc.code}"
    except urllib.error.URLError as exc:
        text = f"__URL_ERROR__:{exc.reason}"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    if not (text.startswith("__URL_ERROR__") or text.startswith("__HTTP_ERROR__:5")):
        cache_path.write_text(text, encoding="utf-8")
    return text


def sheet_csv(cache_dir: Path, refresh_sheet: bool) -> Path:
    path = cache_dir / "pokemon_data.csv"
    if refresh_sheet and path.exists():
        path.unlink()
    if not path.exists():
        text = download(SHEET_CSV_URL, path, delay=0)
        if text.startswith("__"):
            raise RuntimeError(f"Could not download sheet CSV: {text}")
    return path


def raw_page_url(page_name: str, generation: str) -> str:
    title = f"{page_name}_(Pokémon)/Generation_{generation}_learnset"
    return RAW_BASE + "?" + urllib.parse.urlencode({"title": title, "action": "raw"})


def raw_main_url(page_name: str) -> str:
    title = f"{page_name}_(Pokémon)"
    return RAW_BASE + "?" + urllib.parse.urlencode({"title": title, "action": "raw"})


def wiki_page_url(page_name: str, generation: str) -> str:
    title = f"{page_name}_(Pokémon)/Generation_{generation}_learnset"
    return WIKI_BASE + "/" + urllib.parse.quote(title.replace(" ", "_"), safe="/()")


def wiki_main_url(page_name: str) -> str:
    title = f"{page_name}_(Pokémon)"
    return WIKI_BASE + "/" + urllib.parse.quote(title.replace(" ", "_"), safe="/()")


def cache_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:24] + ".wiki"


def page_spec(name: str) -> PageSpec:
    if name in FORM_SPECS:
        page_name, forms, note = FORM_SPECS[name]
        strict_forms = any(
            region in note.casefold()
            for region in ("alolan", "galarian", "hisuian", "paldean")
        )
        return PageSpec(
            name,
            page_name,
            {normalize_heading(f) for f in forms},
            note,
            strict_forms,
        )

    for prefix, region in REGIONAL_PREFIXES.items():
        if name.startswith(prefix):
            base = name[len(prefix) :]
            base = NAME_FIXES.get(base, base)
            form = normalize_heading(f"{region} {base}")
            return PageSpec(name, base, {form}, f"{region} regional form", True)

    fixed = NAME_FIXES.get(name, name)
    return PageSpec(name, fixed, set(), "")


def normalize_heading(value: str) -> str:
    value = re.sub(r"\{\{[^{}|]+\|([^{}|]+).*?\}\}", r"\1", value)
    value = re.sub(r"\[\[(?:[^|\]]+\|)?([^\]]+)\]\]", r"\1", value)
    value = re.sub(r"<[^>]+>", " ", value)
    value = value.replace("’", "'").replace("–", "-").replace("—", "-")
    value = value.replace("&amp;", "&")
    value = value.replace("Pokémon", "").replace("Pokemon", "")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace("♀", " f").replace("♂", " m")
    value = re.sub(r"[^A-Za-z0-9]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value.casefold()


def clean_heading_text(value: str) -> str:
    value = strip_templates(value)
    value = re.sub(r"\[\[(?:[^|\]]+\|)?([^\]]+)\]\]", r"\1", value)
    value = re.sub(r"<[^>]+>", " ", value)
    value = value.replace("’", "'").replace("–", "-").replace("—", "-")
    value = value.replace("&amp;", "&")
    return re.sub(r"\s+", " ", value).strip()


def strip_templates(text: str) -> str:
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    return text


def heading_text(line: str) -> tuple[int, str] | None:
    match = re.match(r"^(=+)\s*(.*?)\s*\1\s*$", line.strip())
    if not match:
        return None
    level = len(match.group(1))
    return level, clean_heading_text(match.group(2))


def find_templates(line: str) -> list[str]:
    found: list[str] = []
    i = 0
    while i < len(line):
        start = line.find("{{learnlist/", i)
        if start == -1:
            break
        depth = 0
        j = start
        while j < len(line) - 1:
            pair = line[j : j + 2]
            if pair == "{{":
                depth += 1
                j += 2
                continue
            if pair == "}}":
                depth -= 1
                j += 2
                if depth == 0:
                    found.append(line[start:j])
                    break
                continue
            j += 1
        i = j
    return found


def split_template(template: str) -> list[str]:
    inner = template[2:-2]
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    i = 0
    while i < len(inner):
        pair = inner[i : i + 2]
        if pair == "{{":
            depth += 1
            current.append(pair)
            i += 2
            continue
        if pair == "}}":
            depth = max(0, depth - 1)
            current.append(pair)
            i += 2
            continue
        if inner[i] == "|" and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(inner[i])
        i += 1
    parts.append("".join(current))
    return parts


def move_field(parts: list[str], start: int = 1) -> tuple[int, str] | None:
    for index in range(start, len(parts) - 2):
        maybe_type = normalize_move(parts[index + 1]).casefold()
        maybe_category = normalize_move(parts[index + 2]).casefold()
        if maybe_type in POKEMON_TYPES and maybe_category in MOVE_CATEGORIES:
            move = normalize_move(parts[index])
            if move:
                return index, move
    return None


def template_level(parts: list[str], move_index: int) -> str:
    for candidate in parts[1:move_index]:
        value = normalize_move(candidate)
        if value and value.casefold() != "n/a":
            return value
    return ""


def category_for_heading(text: str) -> str | None:
    lower = text.casefold()
    if "level" in lower:
        return "level"
    if "tm" in lower or "hm" in lower or "tr" in lower or "machine" in lower:
        return "tm"
    if "breeding" in lower or "egg" in lower:
        return "egg"
    if "tutor" in lower or "tutoring" in lower:
        return "tutor"
    if "transfer" in lower or "prior" in lower or "event" in lower:
        return None
    return None


def template_move(parts: list[str]) -> tuple[str, str, str] | None:
    if not parts:
        return None
    name = parts[0].casefold().strip()
    if not name.startswith("learnlist/") or "null" in name:
        return None
    family = name.split("/", 1)[1].split("/", 1)[0]
    if family.endswith("h") or family.endswith("f"):
        return None
    if family.startswith("level"):
        found = move_field(parts, start=1)
        if found:
            move_index, move = found
            return "level", move, template_level(parts, move_index)
    if family.startswith("tm") or family == "tr":
        found = move_field(parts, start=1)
        if found:
            return "tm", found[1], ""
    if family.startswith("breed"):
        found = move_field(parts, start=1)
        if found:
            return "egg", found[1], ""
    if family.startswith("tutor"):
        found = move_field(parts, start=1)
        if found:
            return "tutor", found[1], ""
    return None


def form_allowed(
    spec: PageSpec,
    active_form: str | None,
    saw_form_heading: bool,
) -> bool:
    if not spec.wanted_forms:
        return True
    if spec.strict_forms:
        if not active_form:
            return False
        return normalize_heading(active_form) in spec.wanted_forms
    if not saw_form_heading:
        return True
    if not active_form:
        return False
    active = normalize_heading(active_form)
    if active in spec.wanted_forms:
        return True
    page_heading = normalize_heading(spec.page_name)
    return active == page_heading and page_heading in spec.wanted_forms


def parse_raw_page(
    text: str, generation: str, source_url: str, spec: PageSpec
) -> tuple[list[SourceMove], list[str]]:
    moves: list[SourceMove] = []
    warnings: list[str] = []
    current_category: str | None = None
    active_form: str | None = None
    saw_form_heading = False
    matched_form_heading = False

    if not text.strip():
        return moves, []
    if text.startswith("__HTTP_ERROR__:404"):
        return moves, []
    if text.startswith("__HTTP_ERROR__") or text.startswith("__URL_ERROR__"):
        return moves, [text]
    if "#REDIRECT" in text[:100].upper():
        return moves, ["redirect page not followed by raw endpoint"]
    if "There is currently no text in this page" in text:
        return moves, []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        heading = heading_text(line)
        if heading:
            level, text_heading = heading
            maybe_category = category_for_heading(text_heading)
            if maybe_category is not None or any(
                blocked in text_heading.casefold()
                for blocked in ("transfer", "prior", "event")
            ):
                current_category = maybe_category
                active_form = None
                continue
            if current_category and level >= 5:
                active_form = text_heading
                saw_form_heading = True
                if normalize_heading(text_heading) in spec.wanted_forms:
                    matched_form_heading = True
                continue

        if current_category not in {"level", "tm", "egg", "tutor"}:
            continue
        if not form_allowed(spec, active_form, saw_form_heading):
            continue

        for template in find_templates(line):
            parsed = template_move(split_template(template))
            if not parsed:
                continue
            parsed_category, move, level = parsed
            if parsed_category != current_category or not move:
                continue
            moves.append(
                SourceMove(
                    parsed_category,
                    move,
                    level=level,
                    generation=generation,
                    source_url=source_url,
                    source_label=f"Bulbapedia Gen {generation} {parsed_category}",
                    form_context=active_form or "",
                )
            )

    if spec.wanted_forms and not matched_form_heading:
        if saw_form_heading or spec.strict_forms:
            warnings.append(
                "wanted form heading not found; no form-specific section matched"
            )
    return moves, warnings


def row_aliases(row: PokemonRow) -> set[str]:
    aliases = {pokemon_name_key(row.name)}
    spec = page_spec(row.name)
    aliases.add(pokemon_name_key(spec.page_name))
    if spec.note:
        aliases.add(pokemon_name_key(spec.note))

    for prefix, region in REGIONAL_PREFIXES.items():
        if row.name.startswith(prefix):
            base = NAME_FIXES.get(row.name[len(prefix) :], row.name[len(prefix) :])
            aliases.add(pokemon_name_key(f"{region} {base}"))

    if row.name == "Rotom N":
        aliases.add(pokemon_name_key("Rotom"))
    if row.name == "P Tauros":
        aliases.add(pokemon_name_key("Paldean Tauros"))
    return {alias for alias in aliases if alias}


def build_row_lookup(rows: list[PokemonRow]) -> tuple[dict[str, list[PokemonRow]], dict[str, list[PokemonRow]]]:
    alias_lookup: dict[str, list[PokemonRow]] = collections.defaultdict(list)
    page_lookup: dict[str, list[PokemonRow]] = collections.defaultdict(list)
    for row in rows:
        for alias in row_aliases(row):
            alias_lookup[alias].append(row)
        page_lookup[pokemon_name_key(page_spec(row.name).page_name)].append(row)
    return alias_lookup, page_lookup


def resolve_doc_pokemon(
    raw_name: str,
    alias_lookup: dict[str, list[PokemonRow]],
    page_lookup: dict[str, list[PokemonRow]],
) -> tuple[list[PokemonRow], str | None]:
    name = DOC_NAME_FIXES.get(raw_name.strip(), raw_name.strip())
    all_forms = bool(re.search(r"\(\s*All Forms\s*\)", name, re.I))
    name = re.sub(r"\(\s*All Forms\s*\)", "", name, flags=re.I).strip()
    key = pokemon_name_key(name)
    if all_forms:
        rows = page_lookup.get(key, [])
        return rows, None if rows else f"unresolved document Pokemon: {raw_name}"
    rows = alias_lookup.get(key, [])
    if not rows:
        return [], f"unresolved document Pokemon: {raw_name}"
    if len(rows) > 1:
        exact = [row for row in rows if pokemon_name_key(row.name) == key]
        if len(exact) == 1:
            return exact, None
        signatures = {
            (pokemon_name_key(page_spec(row.name).page_name), page_spec(row.name).note)
            for row in rows
        }
        if len(signatures) == 1:
            return rows, None
        return [], f"ambiguous document Pokemon: {raw_name} -> {[row.name for row in rows]}"
    return rows, None


def google_doc_text(url: str, cache_dir: Path, delay: float) -> str:
    path = cache_dir / "docs" / cache_key(url)
    text = download(url, path, delay)
    if text.startswith("__"):
        raise RuntimeError(f"Could not download document {url}: {text}")
    return text.lstrip("\ufeff")


def parse_pokemon_block(lines: list[str], start: int) -> tuple[list[str], int]:
    names: list[str] = []
    index = start
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            if names:
                break
            index += 1
            continue
        if line.startswith("The following Pokemon learn "):
            break
        names.append(line)
        index += 1
    return names, index


def parse_weather_doc_moves(
    text: str,
    rows: list[PokemonRow],
    source_url: str,
) -> tuple[dict[int, list[SourceMove]], list[str], collections.Counter[str]]:
    alias_lookup, page_lookup = build_row_lookup(rows)
    moves_by_row: dict[int, list[SourceMove]] = collections.defaultdict(list)
    unresolved: list[str] = []
    stats: collections.Counter[str] = collections.Counter()
    lines = text.splitlines()
    index = 0
    pattern = re.compile(
        r"^The following Pokemon learn (.+?) "
        r"(?:(via TM)|(as \(N\) via Accelerated Techniques)):$"
    )
    while index < len(lines):
        line = lines[index].strip()
        match = pattern.match(line)
        if not match:
            index += 1
            continue
        move = normalize_move(match.group(1))
        category = "tm" if match.group(2) else "natural_tutor"
        source_label = (
            "Weather/Terrain doc TM"
            if category == "tm"
            else "Weather/Terrain doc (N)"
        )
        names, index = parse_pokemon_block(lines, index + 1)
        for name in names:
            resolved, warning = resolve_doc_pokemon(name, alias_lookup, page_lookup)
            if warning:
                unresolved.append(f"{move}: {warning}")
                continue
            for row in resolved:
                moves_by_row[row.row_number].append(
                    SourceMove(
                        category,
                        move,
                        source_url=source_url,
                        source_label=source_label,
                    )
                )
                stats[
                    "weather_doc_tm_moves"
                    if category == "tm"
                    else "weather_doc_natural_tutor_moves"
                ] += 1
    return moves_by_row, unresolved, stats


def parse_versatile_moves(text: str) -> dict[str, list[str]]:
    start = text.find("Versatile Moves")
    if start == -1:
        return {}
    end = text.find("Arcane Move Updates", start)
    section = text[start : end if end != -1 else len(text)]
    result: dict[str, list[str]] = collections.defaultdict(list)
    for line in section.splitlines():
        match = re.match(r"^\s*\*\s*(.+?)\s+\(([^)]+)\)\s*$", line)
        if not match:
            continue
        move = normalize_move(match.group(1))
        move_type = normalize_move(match.group(2))
        if move in VERSATILE_EXCLUDED_MOVES:
            continue
        result[move_type].append(move)
    return dict(result)


def versatile_doc_moves(
    text: str,
    rows: list[PokemonRow],
    source_url: str,
) -> tuple[dict[int, list[SourceMove]], collections.Counter[str]]:
    moves_by_type = parse_versatile_moves(text)
    moves_by_row: dict[int, list[SourceMove]] = collections.defaultdict(list)
    stats: collections.Counter[str] = collections.Counter()
    exception_keys = {pokemon_name_key(name) for name in VERSATILE_EXCEPTIONS}
    for row in rows:
        spec = page_spec(row.name)
        if pokemon_name_key(row.name) in exception_keys or pokemon_name_key(spec.page_name) in exception_keys:
            continue
        row_types = {
            row.values.get("Type1", "").strip(),
            row.values.get("Type2", "").strip(),
        }
        row_types.discard("")
        row_types.discard("None")
        for row_type in sorted(row_types):
            for move in moves_by_type.get(row_type, []):
                moves_by_row[row.row_number].append(
                    SourceMove(
                        "natural_tutor",
                        move,
                        source_url=source_url,
                        source_label="Aether rules doc versatile",
                    )
                )
                stats["rules_doc_versatile_natural_tutor_moves"] += 1
    stats["rules_doc_versatile_moves"] = sum(len(v) for v in moves_by_type.values())
    return moves_by_row, stats


def current_moves(row: PokemonRow) -> dict[str, set[str]]:
    values = row.values
    regular_tutor, natural_tutor = split_tutor_cell(values.get(MOVE_COLUMNS["tutor"], ""))
    result = {
        "tm": split_moves_cell(values.get(MOVE_COLUMNS["tm"], "")),
        "tutor": regular_tutor,
        "egg": split_moves_cell(values.get(MOVE_COLUMNS["egg"], "")),
        "level": set(),
        "natural_tutor": {move_key(move) for move in natural_tutor},
    }
    for column in LEVEL_COLUMNS:
        value = values.get(column, "")
        if value:
            result["level"].add(move_key(value))
    return result


def existing_natural_tutors(row: PokemonRow) -> list[SourceMove]:
    _, natural = split_tutor_cell(row.values.get(MOVE_COLUMNS["tutor"], ""))
    return [
        SourceMove(
            "natural_tutor",
            move,
            source_label="master sheet (N)",
        )
        for move in natural
    ]


def natural_tutor_display(move: SourceMove) -> str:
    return normalize_move(move.move)


def add_addition(
    additions: dict[str, dict[str, dict[str, object]]],
    category: str,
    move_name: str,
    source_label: str,
    source_url: str = "",
) -> None:
    key = move_key(move_name)
    if not key:
        return
    entry = additions[category].setdefault(
        key, {"move": normalize_move(move_name), "sources": []}
    )
    sources = entry["sources"]
    assert isinstance(sources, list)
    source = source_label or source_url or "unknown"
    if source and source not in sources:
        sources.append(source)


def ordered_additions(source_moves: list[SourceMove], existing: dict[str, set[str]]) -> dict[str, list[dict[str, object]]]:
    additions: dict[str, dict[str, dict[str, object]]] = {
        "tm": {},
        "tutor": {},
        "egg": {},
        "natural_tutor": {},
    }
    for move in source_moves:
        category = "natural_tutor" if move.category == "level" else move.category
        if category not in additions:
            continue
        move_name = natural_tutor_display(move) if category == "natural_tutor" else move.move
        key = move_key(move_name)
        if not key:
            continue
        if move.category == "level" and key in existing["level"]:
            continue
        if category != "natural_tutor" and key in existing[category]:
            continue
        add_addition(additions, category, move_name, move.source_label, move.source_url)
    return {
        key: list(values.values())
        for key, values in additions.items()
        if values
    }


def generate_report(
    rows: list[PokemonRow],
    cache_dir: Path,
    delay: float,
    include_docs: bool,
    weather_doc_url: str,
    rules_doc_url: str,
) -> tuple[list[PokemonDiff], dict[str, int], list[str]]:
    diffs: list[PokemonDiff] = []
    stats = collections.Counter()
    doc_unresolved: list[str] = []
    extra_moves_by_row: dict[int, list[SourceMove]] = collections.defaultdict(list)

    if include_docs:
        weather_text = google_doc_text(weather_doc_url, cache_dir, delay)
        weather_moves, weather_unresolved, weather_stats = parse_weather_doc_moves(
            weather_text, rows, weather_doc_url
        )
        for row_number, moves in weather_moves.items():
            extra_moves_by_row[row_number].extend(moves)
        doc_unresolved.extend(weather_unresolved)
        stats.update(weather_stats)

        rules_text = google_doc_text(rules_doc_url, cache_dir, delay)
        versatile_moves, versatile_stats = versatile_doc_moves(
            rules_text, rows, rules_doc_url
        )
        for row_number, moves in versatile_moves.items():
            extra_moves_by_row[row_number].extend(moves)
        stats.update(versatile_stats)

    for index, row in enumerate(rows, start=1):
        spec = page_spec(row.name)
        source_moves: list[SourceMove] = existing_natural_tutors(row)
        source_moves.extend(extra_moves_by_row.get(row.row_number, []))
        sources: list[str] = []
        unresolved: list[str] = []
        notes: list[str] = []
        if spec.note:
            notes.append(spec.note)

        for generation in GENERATIONS:
            url = raw_page_url(spec.page_name, generation)
            display_url = wiki_page_url(spec.page_name, generation)
            text = download(url, cache_dir / "bulbapedia" / cache_key(url), delay)
            parsed, warnings = parse_raw_page(text, generation, display_url, spec)
            if generation == "IX" and not parsed and not warnings:
                main_url = raw_main_url(spec.page_name)
                main_display_url = wiki_main_url(spec.page_name)
                text = download(
                    main_url, cache_dir / "bulbapedia" / cache_key(main_url), delay
                )
                parsed, warnings = parse_raw_page(
                    text, generation, main_display_url, spec
                )
                display_url = main_display_url
            if parsed:
                source_moves.extend(parsed)
                sources.append(display_url)
            for warning in warnings:
                if "missing" in warning or "__HTTP_ERROR__:404" in warning:
                    stats["missing_pages"] += 1
                unresolved.append(f"Gen {generation}: {warning}")

        if not source_moves and not sources and not unresolved:
            unresolved.append("no Bulbapedia learnset pages resolved for Generations VI-IX")

        additions = ordered_additions(source_moves, current_moves(row))
        for move in source_moves:
            if move.source_url:
                sources.append(move.source_url)
        if additions or unresolved:
            diffs.append(
                PokemonDiff(
                    row.row_number,
                    row.name,
                    spec.page_name,
                    sorted(set(sources)),
                    additions,
                    unresolved,
                    notes,
                )
            )
        if index % 100 == 0:
            print(f"Processed {index}/{len(rows)} rows", file=sys.stderr)

    stats["rows_processed"] = len(rows)
    stats["rows_with_report_entries"] = len(diffs)
    stats["rows_with_additions"] = sum(1 for diff in diffs if diff.additions)
    stats["unresolved_entries"] = sum(len(diff.unresolved) for diff in diffs)
    stats["document_unresolved_entries"] = len(doc_unresolved)
    stats["existing_natural_tutor_moves"] = sum(
        len(existing_natural_tutors(row)) for row in rows
    )
    return diffs, dict(stats), doc_unresolved


def format_entries(entries: list[dict[str, object]]) -> str:
    formatted: list[str] = []
    for entry in entries:
        move = str(entry.get("move", ""))
        sources = entry.get("sources", [])
        if isinstance(sources, list) and sources:
            simple_sources = []
            for source in sources:
                source_text = str(source)
                if "http" in source_text:
                    source_text = source_text.split(" (", 1)[0]
                simple_sources.append(source_text)
            formatted.append(f"{move} [{'; '.join(simple_sources)}]")
        else:
            formatted.append(move)
    return ", ".join(formatted)


def markdown_report(
    diffs: list[PokemonDiff],
    stats: dict[str, int],
    ignored_count: int,
    doc_unresolved: list[str],
) -> str:
    lines: list[str] = []
    lines.append("# Pokemon Data Move Update Report")
    lines.append("")
    lines.append(
        "Source: Bulbapedia standard learnset pages for Generations VI, VII, VIII, "
        "and IX; master-sheet (N) tutor markers; Aether custom-move documents."
    )
    lines.append("Mode: add-only; Mega and Primal rows are ignored.")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(f"- Rows processed: {stats.get('rows_processed', 0)}")
    lines.append(f"- Mega/Primal rows ignored: {ignored_count}")
    lines.append(f"- Rows with proposed additions: {stats.get('rows_with_additions', 0)}")
    lines.append(f"- Rows with report entries: {stats.get('rows_with_report_entries', 0)}")
    lines.append(f"- Unresolved form/page notes: {stats.get('unresolved_entries', 0)}")
    lines.append(f"- Document unresolved names: {stats.get('document_unresolved_entries', 0)}")
    lines.append(f"- Existing Natural Tutor entries from sheet `(N)`: {stats.get('existing_natural_tutor_moves', 0)}")
    lines.append(f"- Weather/Terrain doc TM entries matched: {stats.get('weather_doc_tm_moves', 0)}")
    lines.append(f"- Weather/Terrain doc Natural Tutor entries matched: {stats.get('weather_doc_natural_tutor_moves', 0)}")
    lines.append(f"- Rules doc Versatile moves parsed: {stats.get('rules_doc_versatile_moves', 0)}")
    lines.append(f"- Rules doc Versatile Natural Tutor entries matched: {stats.get('rules_doc_versatile_natural_tutor_moves', 0)}")
    lines.append(f"- Missing/unresolved page checks: {stats.get('missing_pages', 0)}")
    if doc_unresolved:
        lines.append("")
        lines.append("## Document Name Issues")
        lines.append("")
        for item in doc_unresolved:
            lines.append(f"- {item}")
    lines.append("")
    lines.append("## Proposed Additions")
    lines.append("")

    for diff in diffs:
        if not diff.additions and not diff.unresolved:
            continue
        lines.append(f"### Row {diff.row_number}: {diff.name}")
        if diff.page_name != diff.name:
            lines.append(f"- Bulbapedia page base: `{diff.page_name}`")
        if diff.notes:
            lines.append(f"- Notes: {'; '.join(diff.notes)}")
        if diff.sources:
            lines.append("- Sources:")
            for source in diff.sources:
                lines.append(f"  - {source}")
        for label, key in [
            ("TM Moves", "tm"),
            ("Tutor Moves", "tutor"),
            ("Egg Moves", "egg"),
            ("Natural Tutor Moves", "natural_tutor"),
        ]:
            values = diff.additions.get(key, [])
            if values:
                lines.append(f"- {label}: {format_entries(values)}")
        if diff.unresolved:
            lines.append("- Unresolved:")
            for item in diff.unresolved:
                lines.append(f"  - {item}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def json_report(
    diffs: list[PokemonDiff],
    stats: dict[str, int],
    ignored_count: int,
    doc_unresolved: list[str],
) -> str:
    payload = {
        "summary": {
            **stats,
            "mega_primal_rows_ignored": ignored_count,
            "mode": "add-only",
            "generations": list(GENERATIONS),
            "document_unresolved": doc_unresolved,
        },
        "rows": [
            {
                "row_number": diff.row_number,
                "name": diff.name,
                "page_name": diff.page_name,
                "sources": diff.sources,
                "additions": diff.additions,
                "unresolved": diff.unresolved,
                "notes": diff.notes,
            }
            for diff in diffs
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def count_ignored(csv_path: Path) -> int:
    with csv_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    return sum(
        1
        for row in rows[1:]
        if row and row[0].strip().startswith(("Mega ", "Primal "))
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache-dir", default=".cache/move_update")
    parser.add_argument("--report-md", default="reports/pokemon_move_update_report.md")
    parser.add_argument("--report-json", default="reports/pokemon_move_update_report.json")
    parser.add_argument("--delay", type=float, default=0.05)
    parser.add_argument("--refresh-sheet", action="store_true")
    parser.add_argument("--weather-doc-url", default=WEATHER_DOC_TXT_URL)
    parser.add_argument("--rules-doc-url", default=RULES_DOC_TXT_URL)
    parser.add_argument("--skip-docs", action="store_true")
    args = parser.parse_args()

    cache_dir = Path(args.cache_dir)
    csv_path = sheet_csv(cache_dir, args.refresh_sheet)
    _, rows = load_sheet(csv_path)
    ignored_count = count_ignored(csv_path)

    diffs, stats, doc_unresolved = generate_report(
        rows,
        cache_dir,
        args.delay,
        include_docs=not args.skip_docs,
        weather_doc_url=args.weather_doc_url,
        rules_doc_url=args.rules_doc_url,
    )

    report_md = Path(args.report_md)
    report_json = Path(args.report_json)
    report_md.parent.mkdir(parents=True, exist_ok=True)
    report_json.parent.mkdir(parents=True, exist_ok=True)
    report_md.write_text(
        markdown_report(diffs, stats, ignored_count, doc_unresolved),
        encoding="utf-8",
    )
    report_json.write_text(
        json_report(diffs, stats, ignored_count, doc_unresolved),
        encoding="utf-8",
    )
    print(f"Wrote {report_md}")
    print(f"Wrote {report_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
