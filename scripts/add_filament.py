"""Adds a filament to the catalog by asking questions, so no JSON is needed.

    python3 scripts/add_filament.py

It first looks whether the filament is already there. If not, you pick a similar
product line to copy the settings from and press Enter to accept each one.
Colours can be hex codes or the names of colours the brand already has.
Nothing is written until you have seen the result and said yes.
"""

import copy
import difflib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from compile_filaments import compile_filaments, get_filaments_from_data, load_json  # noqa: E402
from format_filaments import format_json  # noqa: E402
from lint_filaments import allowed_keys, lint_file  # noqa: E402
from preview_catalog import PLACEHOLDER, squash, tokens  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NAME_LIMIT = 64  # Spoolman refuses to add a filament with a longer name
PER_COLOR = ("name", "hex", "hexes", "transmission_distance")


# --- questions -------------------------------------------------------------


def ask(question: str, default=None, convert=str):
    """Asks until the answer is usable; Enter takes the default."""
    while True:
        shown = "" if default is None else f" [{default}]"
        answer = input(f"{question}{shown}: ").strip()
        if not answer and default is not None:
            return default
        try:
            if answer:
                return convert(answer)
        except ValueError as exc:
            print(f"  {exc}")
            continue
        print("  Please give an answer.")


def number(text: str):
    try:
        value = float(text)
    except ValueError:
        raise ValueError("That is not a number.") from None
    return int(value) if value.is_integer() else value


def yes(question: str) -> bool:
    return ask(f"{question} (y/n)", "n").lower().startswith("y")


def pick(question: str, options: list[str], none: str) -> int | None:
    """Lets the user choose from a numbered list; None when it is none of them."""
    for i, option in enumerate(options, 1):
        print(f"  {i}. {option}")
    print(f"  0. {none}")

    def valid(text):
        if not text.isdigit() or int(text) > len(options):
            raise ValueError(f"Type a number from 0 to {len(options)}.")
        return int(text)
    return (ask(question, convert=valid) or 0) - 1 if options else None


def temperature(label: str, field: str, filament: dict) -> None:
    """Asks for one temperature or a range, and stores it the way the catalog does."""
    old = filament.pop(f"{field}_range", None) or filament.pop(field, None)
    filament.pop(field, None)

    def convert(text):
        found = [int(n) for n in re.findall(r"\d+", text)]
        if len(found) not in (1, 2):
            raise ValueError("Type one temperature, or a range such as 190-230.")
        return found
    default = "-".join(map(str, old)) if isinstance(old, list) else old
    answer = ask(f"{label} in °C, one number or a range", default, convert)
    values = answer if isinstance(answer, list) else convert(str(answer))
    if len(values) == 2:
        filament[f"{field}_range"] = values
    else:
        filament[field] = values[0]


# --- catalog ---------------------------------------------------------------


def search(data: dict, text: str) -> list[dict]:
    """Entries whose name and material contain every word, typos allowed."""
    wanted = set(tokens(text)) - set(tokens(data["manufacturer"]))
    entries = [(e, set(tokens(f"{e['name']} {e['material']}")))
               for e in get_filaments_from_data(data)]
    known = set().union(*(words for _, words in entries))
    # The word itself if the brand uses it, else the ones spelled almost the same.
    accepted = [{w} if w in known else set(difflib.get_close_matches(w, known, cutoff=0.8))
                for w in wanted]
    return [e for e, words in entries if accepted and all(words & a for a in accepted)]


def known_colors(data: dict, name: str) -> dict[str, str]:
    """Hex values the brand uses for a single colour name, with where from.

    A name it doesn't know gives the ones spelled almost the same.
    """
    names = {squash(c["name"]) for f in data["filaments"] for c in f["colors"] if "hex" in c}
    if squash(name) not in names:
        close = difflib.get_close_matches(squash(name), names, n=1, cutoff=0.85)
        name = close[0] if close else name
    found: dict[str, str] = {}
    for filament in data["filaments"]:
        for color in filament["colors"]:
            if "hex" in color and squash(color["name"]) == squash(name):
                found.setdefault(color["hex"].upper()[:6],
                                 filament["name"].replace(PLACEHOLDER, color["name"]))
    return found


def ask_hexes(data: dict) -> list[str]:
    print("\nColours: hex codes or names this brand already uses, separated by commas.")
    while True:
        result = []
        for part in ask("Colour(s)").split(","):
            part = part.strip()
            if re.fullmatch(r"#?[0-9a-fA-F]{6}", part):
                result.append(part.strip("#").upper())
                continue
            found = known_colors(data, part)
            if len(found) == 1:
                print("  {} is {}".format(part, *(f"{h}, from {w}" for h, w in found.items())))
            if len(found) > 1:
                print(f"{part} has more than one shade:")
                choice = pick("Which one", [f"{h}  {w}" for h, w in found.items()], "none")
                found = {} if choice in (None, -1) else {list(found)[choice]: ""}
            if not found:
                print(f"  No colour known for {part!r}. Give its hex code instead.")
                break
            result += found
        else:
            return result


def new_color(name: str, hexes: list[str], line: dict | None) -> dict:
    """A colour in the style of the line's others, such as finish or direction."""
    like = next((c for c in (line or {}).get("colors", [])
                 if ("hexes" in c) == (len(hexes) > 1)), {})
    color = {"name": name}
    color.update({"hexes": hexes} if len(hexes) > 1 else {"hex": hexes[0]})
    color.update({k: v for k, v in like.items() if k not in PER_COLOR})
    if len(hexes) > 1 and not (color.get("multi_color_direction")
                               or (line or {}).get("multi_color_direction")):
        along = yes("Do the colours change along the length, like a rainbow or gradient spool?")
        color["multi_color_direction"] = "longitudinal" if along else "coaxial"
    return color


def new_line(line: dict | None) -> dict:
    """A product line, using another line's settings as the defaults."""
    line = line or {}
    result = copy.deepcopy({k: v for k, v in line.items() if k != "colors"})
    print("\nPress Enter to keep the value in [brackets].")
    name = ask("Product line without brand or colour, or - for none",
               line.get("name", "").replace(PLACEHOLDER, "").strip() or "-")
    result["name"] = PLACEHOLDER if name == "-" else f"{name} {PLACEHOLDER}"
    result["material"] = ask("Material", line.get("material"))
    result["density"] = ask("Density in g/cm³", line.get("density"), number)
    old = (line.get("weights") or [{}])[0]
    weight = {"weight": ask("Filament weight in grams", old.get("weight"), number),
              "spool_weight": ask("Empty spool weight in grams", old.get("spool_weight"), number)}
    kind = ask("Spool type: plastic, cardboard, metal or unknown",
               old.get("spool_type") or "unknown").lower()
    if kind in ("plastic", "cardboard", "metal"):
        weight["spool_type"] = kind
    result["weights"] = [weight]
    result["diameters"] = [ask("Diameter in mm", 1.75, number)]
    temperature("Nozzle temperature", "extruder_temp", result)
    temperature("Bed temperature", "bed_temp", result)
    return result


def find_brand(name: str) -> tuple[Path, dict]:
    for path in sorted(Path("filaments").glob("*.json")):
        data = load_json(path)
        if squash(data["manufacturer"]) == squash(name):
            return path, data
    print(f"{name} is a new brand.")
    file = re.sub(r"[^a-z0-9]", "", name.lower())
    if not file:
        sys.exit("The brand needs at least one letter or digit.")
    return Path(f"filaments/{file}.json"), {"manufacturer": name, "filaments": []}


def insert(data: dict, line: dict | None, color: dict, fresh: dict | None) -> list[dict]:
    """Adds the colour to its line, or a new line after it; returns new entries."""
    before = {e["id"] for e in get_filaments_from_data(data)}
    if fresh is None:
        line["colors"].append(color)
    else:
        at = data["filaments"].index(line) + 1 if line else len(data["filaments"])
        data["filaments"].insert(at, {**fresh, "colors": [color]})
    entries = list(get_filaments_from_data(data))
    if len({e["id"] for e in entries}) != len(entries):
        sys.exit("This filament is already in the catalog. Nothing was changed.")
    return [e for e in entries if e["id"] not in before]


def save(path: Path, data: dict) -> None:
    """Writes the file and rebuilds the catalog, undoing both if that fails."""
    compiled = Path("filaments.json")
    old = {p: p.read_bytes() if p.exists() else None for p in (path, compiled)}
    try:
        path.write_text(format_json(json.dumps(data)), encoding="utf-8", newline="\n")
        compile_filaments()
    except Exception:
        for file, content in old.items():
            file.unlink(missing_ok=True) if content is None else file.write_bytes(content)
        raise


def main() -> None:
    os.chdir(ROOT)
    path, data = find_brand(ask("Brand"))

    text = ask("\nWhat does the label say? Product and colour")
    found = search(data, text)
    if found:
        print("\nAlready in the catalog:")
        for entry in found[:15]:
            print(f"  {entry['name']} | {entry['material']} {entry['weight']:g} g "
                  f"{entry['diameter']} mm")
        if yes("Is it one of these?"):
            print("Nothing to add. In Spoolman, search for that name when adding a filament.")
            return

    # Lines sharing the most words with the label come first.
    lines = sorted(data["filaments"], key=lambda f: -len(
        set(tokens(text)) & set(tokens(f"{f['name']} {f['material']}"))))[:12]
    line = None
    if lines:
        print("\nWhich product line is most like it?")
        choice = pick("Line", [
            f"{f['name'].replace(PLACEHOLDER, '').strip() or '(no line name)'} | {f['material']} "
            f"{'/'.join(format(w['weight'], 'g') for w in f['weights'])} g, "
            f"e.g. {f['colors'][0]['name']}" for f in lines], "none, start from scratch")
        line = None if choice == -1 else lines[choice]

    same = line is not None and yes("Is it only a new colour of exactly that line?")
    name = ask("\nColour name")
    color = new_color(name, ask_hexes(data), line)
    fresh = None if same else new_line(line)
    full = (fresh or line)["name"]
    while (length := len(full.replace(PLACEHOLDER, color["name"]))) > NAME_LIMIT:
        print(f"\n{full.replace(PLACEHOLDER, color['name'])!r} has {length} characters, "
              f"but Spoolman allows {NAME_LIMIT}.")
        name = color["name"] = ask("Shorter colour name")
    entries = insert(data, line, color, fresh)

    print("\nThis will be added:")
    for e in entries:
        print(f"  {e['manufacturer']} {e['name']} | {e['material']} {e['weight']:g} g, "
              f"{e['diameter']} mm, spool {e['spool_weight'] or '?'} g, "
              f"{'/'.join(e['color_hexes'] or [e['color_hex']])}")
    if not yes("Save it?"):
        print("Nothing was changed.")
        return
    save(path, data)

    title = name.replace('"', "'")
    report = lint_file(path, allowed_keys(load_json(Path("filaments.schema.json"))), "HEAD")
    for where, message, _ in report.errors + report.warnings:
        print(f"check: {where}: {message}")
    print(f"\nSaved to {path}. To publish it:\n"
          f"  git add {path} && git add -f filaments.json\n"
          f"  git commit -m \"{data['manufacturer']}: add {title}\"\n"
          "  git push\n"
          "Then restart Spoolman once the Pages deploy is done.")


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        sys.exit("\nStopped. Nothing was changed.")
