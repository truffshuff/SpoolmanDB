"""Syncs this fork with upstream while keeping the fork's own catalog entries.

    python3 scripts/sync_upstream.py            # report only, changes nothing
    python3 scripts/sync_upstream.py --apply    # merge on a sync/... branch

Never pushes. The catalog is merged entry by entry instead of line by line:

* The result starts as upstream's catalog, so upstream wins every conflict.
* Entries the fork added since the last sync point are put back on top.
* An addition upstream now has too is dropped, even if case, punctuation, word
  order or spool type differ.
* An addition that looks like a renamed upstream product stops --apply until
  scripts/sync_decisions.json says whether it is the same product.

Everything outside the catalog goes through a normal git merge.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from compile_filaments import compile_filaments, expand_filament_data  # noqa: E402
from format_filaments import format_json  # noqa: E402
from preview_catalog import squash, tokens  # noqa: E402

DECISIONS = Path("scripts/sync_decisions.json")
MATERIALS = "materials.json"
COMPILED = "filaments.json"


def git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8")
    if check and done.returncode:
        sys.exit(f"git {' '.join(args)} failed:\n{done.stdout}{done.stderr}")
    return done.stdout.strip("\n")


def is_catalog(path: str) -> bool:
    return bool(re.fullmatch(r"filaments/[^/]+\.json", path)) or path == MATERIALS


def read_catalog(ref: str) -> dict[str, dict]:
    paths = git("ls-tree", "--name-only", ref, "filaments/").splitlines()
    return {p: json.loads(git("show", f"{ref}:{p}")) for p in paths if is_catalog(p)}


# --- catalog merge ---------------------------------------------------------


def compiled(catalog: dict[str, dict]) -> dict[str, dict]:
    return {
        entry["id"]: entry
        for data in catalog.values()
        for filament in data["filaments"]
        for entry in expand_filament_data(data["manufacturer"], filament)
    }


def product_key(entry: dict) -> tuple:
    """Identifies a product however its name is punctuated or ordered.

    Words are a set, so "Satin Satin Black" equals "Satin Black". Spool type is
    left out: a fork entry without one is still the same product.
    """
    return (
        squash(entry["manufacturer"]),
        squash(entry["material"]),
        frozenset(tokens(entry["name"])),
        round(entry["weight"]),
        entry["diameter"],
    )


def pieces(manufacturer: str, filament: dict):
    """Splits a filament into its single weight x diameter x colour entries."""
    for diameter in filament["diameters"]:
        for weight in filament["weights"]:
            for color in filament["colors"]:
                single = {**filament, "diameters": [diameter], "weights": [weight],
                          "colors": [color]}
                yield single, next(expand_filament_data(manufacturer, single))


def regroup(singles: list[dict]) -> list[dict]:
    """Joins pieces of one filament back into as few filaments as possible."""
    by_color: dict[str, list[dict]] = {}
    for single in singles:
        by_color.setdefault(json.dumps(single["colors"][0]), []).append(single)

    groups: dict[str, dict] = {}
    for parts in by_color.values():
        by_diameter: dict[float, list] = {}
        for part in parts:
            by_diameter.setdefault(part["diameters"][0], []).append(part["weights"][0])
        # Diameters that come in the same weights can share one filament.
        by_weights: dict[str, list] = {}
        for diameter, weights in by_diameter.items():
            by_weights.setdefault(json.dumps(weights), []).append(diameter)
        for weights, diameters in by_weights.items():
            group = groups.setdefault(
                json.dumps([weights, diameters]),
                {**parts[0], "weights": json.loads(weights), "diameters": diameters,
                 "colors": []},
            )
            group["colors"].append(parts[0]["colors"][0])
    return list(groups.values())


def same_line(a: dict, b: dict) -> bool:
    """True when colours of a can be appended to b without changing anything.

    spool_weight is ignored, so an upstream correction applies to them too.
    """
    def shape(f):
        rest = {k: v for k, v in f.items() if k not in ("weights", "colors")}
        return rest, [(w["weight"], w.get("spool_type")) for w in f["weights"]]
    return shape(a) == shape(b)


def load_decisions(path: Path = DECISIONS) -> list[dict]:
    decisions = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    for d in decisions:
        if not isinstance(d["same_product"], bool):
            sys.exit(f"{path}: set same_product to true or false for {d['fork']['name']!r}")
    return decisions


def decision_for(decisions, manufacturer, filament):
    return [d for d in decisions
            if (d["manufacturer"], d["fork"]["name"], d["fork"]["material"])
            == (manufacturer, filament["name"], filament["material"])]


def lookalikes(manufacturer: str, filament: dict, upstream: dict) -> list[dict]:
    """Upstream filaments sharing most colours, by both name and hex value."""
    def swatches(f):
        for c in f["colors"]:
            yield squash(c["name"]), tuple(h.upper() for h in c.get("hexes") or [c["hex"]])

    def base(material):
        return re.split(r"[-+ ]", material.upper())[0]

    mine = set(swatches(filament))
    weights = {round(w["weight"]) for w in filament["weights"]}
    return [
        other
        for data in upstream.values()
        if squash(data["manufacturer"]) == squash(manufacturer)
        for other in data["filaments"]
        if base(other["material"]) == base(filament["material"])
        and (other["name"], other["material"]) != (filament["name"], filament["material"])
        and weights & {round(w["weight"]) for w in other["weights"]}
        and set(filament["diameters"]) & set(other["diameters"])
        and len(mine & set(swatches(other))) * 2 >= len(mine)
    ]


def merge_catalog(base: dict, fork: dict, upstream: dict, decisions: list[dict]):
    """Returns the merged catalog and a report of every choice made."""
    base_ids, fork_ids, up_ids = compiled(base), compiled(fork), compiled(upstream)
    up_products = {product_key(e): e for e in up_ids.values()}
    merged = json.loads(json.dumps(upstream))
    report = {"kept": [], "dropped": [], "overruled": [], "undecided": []}

    # The fork edited or removed something it did not add: upstream wins.
    for id_, entry in base_ids.items():
        if id_ in up_ids and fork_ids.get(id_) not in (entry, up_ids[id_]):
            report["overruled"].append(id_)

    for path, data in fork.items():
        maker = data["manufacturer"]
        for filament in data["filaments"]:
            added = [(s, e) for s, e in pieces(maker, filament) if e["id"] not in base_ids]
            if not added:
                continue

            rulings = decision_for(decisions, maker, filament)
            alias = next((d["upstream"] for d in rulings if d["same_product"]), {})
            survivors = []
            for single, entry in added:
                single = {**single, **alias}
                match = up_products.get(product_key(next(expand_filament_data(maker, single))))
                if match:
                    report["dropped"].append((entry, match))
                else:
                    survivors.append(single)

            for addition in regroup(survivors):
                ruled = [d["upstream"] for d in rulings]
                report["undecided"] += [
                    (maker, addition, other)
                    for other in lookalikes(maker, addition, upstream)
                    if {"name": other["name"], "material": other["material"]} not in ruled
                ]
                target = path if path in merged else next(
                    (p for p, d in merged.items()
                     if squash(d["manufacturer"]) == squash(maker)), path)
                home = merged.setdefault(target, {**data, "filaments": []})
                line = next((f for f in home["filaments"] if same_line(f, addition)), None)
                if line:
                    line["colors"] += addition["colors"]
                else:
                    home["filaments"].append(addition)
                report["kept"] += expand_filament_data(home["manufacturer"], addition)

    verify(merged, up_ids, report["kept"])
    return merged, report


def verify(merged: dict, up_ids: dict, kept: list[dict]) -> None:
    """Checks the merge itself: upstream untouched, additions there, no extras."""
    total = sum(len(f["weights"]) * len(f["diameters"]) * len(f["colors"])
                for d in merged.values() for f in d["filaments"])
    result = compiled(merged)
    if total != len(result):
        raise ValueError("the merged catalog has duplicate ids")
    changed = [i for i, e in up_ids.items() if result.get(i) != e]
    if changed:
        raise ValueError(f"upstream entries were changed: {changed[:5]}")
    if set(result) != set(up_ids) | {e["id"] for e in kept}:
        raise ValueError("the merged catalog does not match the report")


def merge_materials(base: str, fork: str, upstream: str):
    """Appends the fork's own materials to upstream's text, leaving it as is."""
    def by_name(text):
        return {squash(m["material"]): m for m in json.loads(text)}

    old, mine, theirs = by_name(base), by_name(fork), by_name(upstream)
    kept = [m for k, m in mine.items() if k not in old and k not in theirs]
    dropped = [m["material"] for k, m in mine.items() if k not in old and k in theirs]
    overruled = [m["material"] for k, m in old.items()
                 if k in theirs and mine.get(k) not in (m, theirs[k])]
    if kept:
        body = json.dumps(kept, ensure_ascii=False, indent=4)[1:]  # without the "["
        upstream = re.sub(r"\s*\]\s*$", "", upstream) + "," + body + "\n"
    json.loads(upstream)
    return upstream, kept, dropped, overruled


# --- report ----------------------------------------------------------------


def print_report(report: dict, materials: tuple, lost: list[str]) -> None:
    _, mat_kept, mat_dropped, mat_overruled = materials

    print(f"\nKept from the fork: {len(report['kept'])} entries")
    lines: dict[tuple, int] = {}
    for e in report["kept"]:
        key = (e["manufacturer"], e["material"])
        lines[key] = lines.get(key, 0) + 1
    for (maker, material), count in lines.items():
        print(f"  {maker} {material}: {count}")
    print(f"  materials: {', '.join(m['material'] for m in mat_kept) or 'none'}")

    print(f"\nDropped, upstream has them: {len(report['dropped']) + len(mat_dropped)}")
    for mine, theirs in report["dropped"]:
        diff = [f"{k} {mine[k]} -> {theirs[k]}" for k in mine
                if k != "id" and mine[k] != theirs[k]
                and str(mine[k]).upper() != str(theirs[k]).upper()]
        print(f"  {mine['id']}" + (f"  ({'; '.join(diff)})" if diff else ""))
    for name in mat_dropped:
        print(f"  material {name}")

    overruled = report["overruled"] + [f"material {m}" for m in mat_overruled]
    if overruled:
        print(f"\nFork edits or removals replaced by upstream's version: {len(overruled)}")
        for item in overruled:
            print(f"  {item}")

    if lost:
        print(f"\nIDs in the fork today that will no longer exist: {len(lost)}")
        for id_ in lost:
            print(f"  {id_}")
        print("  Run scripts/relink_spoolman.py to see which of them your Spoolman uses.")

    if report["undecided"]:
        print(f"\nNeeds a decision, may be the same product: {len(report['undecided'])}")
        print(f"Add each to {DECISIONS}, with same_product true (use upstream's) "
              "or false (keep both):")
        for maker, mine, theirs in report["undecided"]:
            print(json.dumps({
                "manufacturer": maker,
                "fork": {k: mine[k] for k in ("name", "material")},
                "upstream": {k: theirs[k] for k in ("name", "material")},
                "same_product": None,
            }, ensure_ascii=False, indent=4))


# --- git -------------------------------------------------------------------


def apply(ref: str, merged: dict, materials: str, summary: str) -> None:
    start = git("branch", "--show-current")
    branch = f"sync/upstream-{date.today()}" if start in ("main", "master") else None
    if branch:
        git("switch", "-c", branch)
    tracks_compiled = bool(git("ls-files", COMPILED))

    git("merge", "--no-ff", "--no-commit", ref, check=False)
    if not git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False):
        sys.exit("git could not start the merge; run it by hand to see why")
    # Catalog conflicts don't matter, those files are written below.
    conflicts = [p for p in git("diff", "--name-only", "--diff-filter=U").splitlines()
                 if not is_catalog(p) and p != COMPILED]
    if conflicts:
        git("merge", "--abort")
        if branch:
            git("switch", start)
            git("branch", "-d", branch)
        sys.exit("Merge undone. Conflicts outside the catalog need a manual merge first:\n  "
                 + "\n  ".join(conflicts))

    for path in Path("filaments").glob("*.json"):
        if path.as_posix() not in merged:
            path.unlink()
    for path, data in merged.items():
        text = format_json(json.dumps(data))
        Path(path).write_text(text, encoding="utf-8", newline="\n")
    Path(MATERIALS).write_text(materials, encoding="utf-8", newline="\n")
    compile_filaments()

    git("add", "-A", "filaments", MATERIALS)
    if tracks_compiled:
        git("add", "-f", COMPILED)  # gitignored upstream, committed in this fork
    git("commit", "-m", summary)
    print(f"\nCommitted on {git('branch', '--show-current')}. Nothing was pushed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--apply", action="store_true", help="do the merge and commit it")
    parser.add_argument("--ref", default="upstream/main", help="what to sync with")
    parser.add_argument("--no-fetch", action="store_true", help="use the ref as it is")
    args = parser.parse_args()

    if not args.no_fetch:
        git("fetch", args.ref.split("/")[0])
    if args.apply and git("status", "--porcelain"):
        sys.exit("The working tree has uncommitted changes; commit or stash them first.")

    behind = int(git("rev-list", "--count", f"HEAD..{args.ref}"))
    print(f"{behind} commit(s) behind {args.ref}")
    if not behind:
        return

    base = git("merge-base", "HEAD", args.ref)
    fork, upstream = read_catalog("HEAD"), read_catalog(args.ref)
    merged, report = merge_catalog(read_catalog(base), fork, upstream, load_decisions())
    materials = merge_materials(
        *(git("show", f"{r}:{MATERIALS}") + "\n" for r in (base, "HEAD", args.ref)))
    result = compiled(merged)
    print_report(report, materials, sorted(set(compiled(fork)) - set(result)))

    if not args.apply:
        print("\nReport only. Run again with --apply to merge.")
        return
    if report["undecided"]:
        sys.exit("\nNothing changed: decide the entries above first.")
    apply(args.ref, merged, materials[0],
          f"Merge {args.ref} into fork\n\n"
          f"Synced with {git('rev-parse', '--short', args.ref)}. "
          f"Kept {len(report['kept'])} fork entries, dropped "
          f"{len(report['dropped'])} that upstream now has.")


if __name__ == "__main__":
    main()
