"""Self-check for sync_upstream. Run with: python3 scripts/test_sync_upstream.py"""

import copy
import json
import tempfile
from pathlib import Path

from sync_upstream import compiled, load_decisions, merge_catalog, merge_materials


def filament(name="{color_name}", material="PLA", colors=("Black",), weights=(1000,), **extra):
    return {
        "name": name, "material": material, "density": 1.24,
        "weights": [{"weight": w, "spool_weight": 200, "spool_type": "plastic"} for w in weights],
        "diameters": [1.75],
        "colors": [{"name": c, "hex": f"{sum(map(ord, c)):06X}"} for c in colors],
        **extra,
    }


def catalog(*filaments, maker="Acme", path="filaments/acme.json"):
    return {path: {"manufacturer": maker, "filaments": copy.deepcopy(list(filaments))}}


def names(merged):
    return sorted(e["name"] for e in compiled(merged).values())


def test_catalog():
    base = catalog(filament(colors=["Black", "Purple"]))

    # Both sides add colours; the shared one is dropped, a rename isn't undone.
    fork = catalog(filament(colors=["Black", "Purple", "Red", "Navy Blue"]))
    up = catalog(filament(colors=["Black", "Deep Purple", "Navy-Blue"]))
    merged, report = merge_catalog(base, fork, up, [])
    assert names(merged) == ["Black", "Deep Purple", "Navy-Blue", "Red"]
    assert len(merged["filaments/acme.json"]["filaments"]) == 1
    assert len(report["dropped"]) == 1

    # Syncing the result again keeps the same additions.
    again, _ = merge_catalog(up, merged, up, [])
    assert again == merged

    # Upstream wins on edited fields and on entries the fork removed.
    fork = catalog(filament(colors=["Black"], density=9))
    merged, report = merge_catalog(base, fork, base, [])
    assert merged == base and len(report["overruled"]) == 2

    # Only the weight the fork added is carried over.
    fork = catalog(filament(colors=["Black", "Purple"], weights=[1000, 3000]))
    merged, report = merge_catalog(base, fork, base, [])
    assert [e["weight"] for e in report["kept"]] == [3000, 3000]

    # A missing spool type or a doubled word is still the same product.
    mine = filament("Satin {color_name}", colors=["Satin Red"])
    del mine["weights"][0]["spool_type"]
    up = catalog(filament("Satin {color_name}", colors=["Red"]))
    merged, _ = merge_catalog({}, catalog(mine), up, [])
    assert merged == up

    # Upstream adds the fork's brand under another file name.
    up = catalog(filament(colors=["Red"]), path="filaments/acme3d.json")
    merged, _ = merge_catalog({}, catalog(filament(colors=["Red", "Blue"])), up, [])
    assert list(merged) == ["filaments/acme3d.json"] and names(merged) == ["Blue", "Red"]


def test_decisions():
    fork = catalog(filament("HT-GF {color_name}", colors=["Red", "Blue", "Pink"]))
    up = catalog(filament("HT {color_name}", "PLA-GF12", colors=["Red", "Blue"]))
    assert len(merge_catalog({}, fork, up, [])[1]["undecided"]) == 1

    ruling = {"manufacturer": "Acme",
              "fork": {"name": "HT-GF {color_name}", "material": "PLA"},
              "upstream": {"name": "HT {color_name}", "material": "PLA-GF12"}}
    merged, report = merge_catalog({}, fork, up, [{**ruling, "same_product": True}])
    assert names(merged) == ["HT Blue", "HT Pink", "HT Red"] and not report["undecided"]
    merged, report = merge_catalog({}, fork, up, [{**ruling, "same_product": False}])
    assert len(names(merged)) == 5 and not report["undecided"]

    # The snippet the report prints must not count until it is filled in.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "decisions.json"
        path.write_text(json.dumps([{**ruling, "same_product": None}]))
        try:
            load_decisions(path)
        except SystemExit:
            pass
        else:
            raise AssertionError("an unanswered decision was accepted")


def test_materials():
    base = '[\n    {\n        "material": "PVB",\n        "density": 1.10\n    }\n]\n'
    fork = json.dumps([{"material": "PVB", "density": 1.1}, {"material": "PA12-CF", "density": 1.14},
                       {"material": "New", "density": 2}])
    up = base.replace("\n]", ',\n    {\n        "material": "NEW",\n        "density": 3\n    }\n]')
    text, kept, dropped, overruled = merge_materials(base, fork, up)
    assert "1.10" in text and [m["material"] for m in json.loads(text)] == ["PVB", "NEW", "PA12-CF"]
    assert len(kept) == 1 and dropped == ["New"] and not overruled


if __name__ == "__main__":
    test_catalog()
    test_decisions()
    test_materials()
    print("ok (sync_upstream)")
