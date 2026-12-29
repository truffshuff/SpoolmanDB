"""Repairs Spoolman filaments whose catalog ID was renamed or removed.

    python3 scripts/relink_spoolman.py --url https://spoolman.example.com
    ... --map OLD_ID=NEW_ID     # confirm a match the report could only suggest
    ... --apply                 # write the clear and confirmed matches

SPOOLMAN_URL can be set instead of --url. Without --apply nothing is written,
so it can also be run on a sync branch to see what that sync would affect.

Only the catalog ID (external_id) of a filament is ever changed. A match is
clear when brand, material, weight, diameter and every word of the name agree;
anything less is listed for you to confirm with --map.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from compile_filaments import get_filaments_from_data, load_json  # noqa: E402
from preview_catalog import squash, tokens  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BACKUPS = Path.home() / "spoolman-backups"


# --- matching --------------------------------------------------------------


def words(name: str, material: str, maker: str) -> frozenset:
    """The words that identify a product: no brand, material or old brand name."""
    name = re.sub(r"\(formerly[^)]*\)", " ", name, flags=re.IGNORECASE)
    found = frozenset("grey" if t == "gray" else t for t in tokens(name))
    return found - set(tokens(material)) - set(tokens(maker))


def colors(item: dict) -> list[str]:
    """Colours of a catalog entry or of a Spoolman filament."""
    many = item.get("color_hexes") or (item.get("multi_color_hexes") or "").split(",")
    found = [c for c in many if c] or [item.get("color_hex") or ""]
    return [c.strip("#").upper()[:6] for c in found]


def candidates(filament: dict, catalog: dict[str, dict]) -> tuple[list[str], list[str]]:
    """Catalog IDs that clearly are this filament, and ones that may be, best first."""
    vendor = filament.get("vendor") or {}
    maker = vendor.get("external_id") or vendor.get("name") or ""
    material = filament.get("material") or ""
    mine = words(filament.get("name") or "", material, maker)
    spool_type = filament["external_id"][-2:]  # the ID ends in _p, _c, _m or _n

    clear, possible = [], []
    for id_, entry in catalog.items():
        if (squash(entry["manufacturer"]), entry["weight"], entry["diameter"]) != (
                squash(maker), filament.get("weight"), filament.get("diameter")):
            continue
        theirs = words(entry["name"], entry["material"], entry["manufacturer"])
        same_material = squash(entry["material"]) == squash(material)
        related = tokens(entry["material"])[:1] == tokens(material)[:1]
        if mine == theirs and same_material:
            clear.append(id_)
        elif mine == theirs or (related and mine and theirs
                                and (mine < theirs or theirs < mine)):
            possible.append((colors(entry) != colors(filament), not same_material,
                             len(mine ^ theirs), id_))

    if len(clear) > 1:  # the same product on different spools
        clear = [i for i in clear if i.endswith(spool_type)] or clear
    ranked = [id_ for *_, id_ in sorted(possible)]
    return (clear, ranked) if len(clear) == 1 else ([], clear + ranked)


def plan(filaments: list[dict], catalog: dict[str, dict], confirmed: dict[str, str]):
    """Sorts the filaments with a missing ID by what can be done about them."""
    owner = {f["external_id"]: f["id"] for f in filaments if f.get("external_id")}
    missing = [f for f in filaments
               if f.get("external_id") and f["external_id"] not in catalog]

    unknown = set(confirmed) - {f["external_id"] for f in missing}
    if unknown:
        raise ValueError(f"--map: not a missing ID in Spoolman: {', '.join(sorted(unknown))}")
    absent = {new for new in confirmed.values() if new not in catalog}
    if absent:
        raise ValueError(f"--map: not in the catalog: {', '.join(sorted(absent))}")

    result = {"relink": [], "taken": [], "choose": [], "none": []}
    for filament in missing:
        if filament["external_id"] in confirmed:
            clear, possible = [confirmed[filament["external_id"]]], []
        else:
            clear, possible = candidates(filament, catalog)
        free = [i for i in clear or possible if i not in owner]
        if clear and free:
            result["relink"].append((filament, clear[0]))
        elif free:
            result["choose"].append((filament, free[:3]))
        elif clear or possible:  # every match belongs to another filament
            taken = (clear or possible)[0]
            result["taken"].append((filament, taken, owner[taken]))
        else:
            result["none"].append(filament)

    # Two filaments must not end up sharing one ID.
    targets = Counter(new for _, new in result["relink"])
    for pair in [p for p in result["relink"] if targets[p[1]] > 1]:
        result["relink"].remove(pair)
        result["choose"].append((pair[0], [pair[1]]))
    return result


# --- Spoolman --------------------------------------------------------------


def call(url: str, method: str, path: str, body: dict | None = None):
    request = urllib.request.Request(
        f"{url.rstrip('/')}/api/v1{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "relink-spoolman"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        sys.exit(f"{method} {path} failed: {exc.code} {exc.read().decode()[:300]}")
    except urllib.error.URLError as exc:
        sys.exit(f"Could not reach Spoolman: {exc.reason}")


def read(url: str) -> tuple[list[dict], list[dict]]:
    # Archived spools count too: a filament with only those is still in use.
    return call(url, "GET", "/filament"), call(url, "GET", "/spool?allow_archived=true")


def relink(url: str, pairs: list, filaments: list[dict], spools: list[dict]) -> None:
    served = {entry["id"] for entry in call(url, "GET", "/external/filament")}
    late = [new for _, new in pairs if new not in served]
    if late:
        sys.exit("\nNothing changed: Spoolman hasn't loaded these IDs yet. Publish the "
                 "catalog and restart Spoolman first.\n  " + "\n  ".join(late))

    BACKUPS.mkdir(exist_ok=True)
    backup = BACKUPS / f"relink-{datetime.now():%Y%m%d-%H%M%S}.json"
    backup.write_text(json.dumps({"filaments": filaments, "spools": spools}, indent=1),
                      encoding="utf-8")
    print(f"\nSaved the current filaments and spools to {backup}")

    expected = {f["id"]: f for f in filaments}
    for filament, new in pairs:
        call(url, "PATCH", f"/filament/{filament['id']}", {"external_id": new})
        expected[filament["id"]] = {**filament, "external_id": new}

    after, _ = read(url)
    wrong = [f["id"] for f in after if f != expected.get(f["id"])]
    if wrong or len(after) != len(expected):
        sys.exit(f"Check these filaments, they are not as expected: {wrong}")
    print(f"Relinked {len(pairs)} filament(s). Read back: nothing else changed.")


# --- command line ----------------------------------------------------------


def print_plan(result: dict, spools: list[dict]) -> None:
    count = Counter(s["filament"]["id"] for s in spools)

    def show(filament):
        print(f"  {filament['id']}  {filament.get('name')}  ({count[filament['id']]} spools)")
        print(f"      old  {filament['external_id']}")

    if result["relink"]:
        print(f"\nReady to relink: {len(result['relink'])}")
        for filament, new in result["relink"]:
            show(filament)
            print(f"      new  {new}")
    if result["choose"]:
        print(f"\nNeed your choice: {len(result['choose'])}  (add --map 'OLD=NEW')")
        for filament, options in result["choose"]:
            show(filament)
            for option in options:
                print(f"      maybe  {option}")
    if result["taken"]:
        print(f"\nProbably in Spoolman already, under the new ID: {len(result['taken'])}")
        for filament, new, other in result["taken"]:
            show(filament)
            print(f"      filament {other} has  {new}")
    if result["none"]:
        print(f"\nNothing similar in the catalog: {len(result['none'])}")
        for filament in result["none"]:
            show(filament)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--url", default=os.getenv("SPOOLMAN_URL"), help="Spoolman's address")
    parser.add_argument("--map", action="append", default=[], metavar="OLD=NEW",
                        help="confirm a match; can be repeated")
    parser.add_argument("--apply", action="store_true", help="write the matches to Spoolman")
    args = parser.parse_args()
    if not args.url:
        parser.error("give --url or set SPOOLMAN_URL")
    if any(m.count("=") != 1 for m in args.map):
        parser.error("--map needs OLD_ID=NEW_ID")

    catalog = {entry["id"]: entry
               for path in sorted((ROOT / "filaments").glob("*.json"))
               for entry in get_filaments_from_data(load_json(path))}
    filaments, spools = read(args.url)
    try:
        result = plan(filaments, catalog, dict(m.split("=") for m in args.map))
    except ValueError as exc:
        sys.exit(str(exc))

    missing = sum(map(len, result.values()))
    print(f"{len(filaments)} filaments in Spoolman, {missing} with an ID that is not "
          "in this catalog")
    print_plan(result, spools)
    if not result["relink"]:
        return
    if args.apply:
        relink(args.url, result["relink"], filaments, spools)
    else:
        print("\nReport only. Add --apply to relink the ones that are ready.")


if __name__ == "__main__":
    main()
