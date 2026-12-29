"""Self-check for add_filament. Run with: python3 scripts/test_add_filament.py"""

import contextlib
import io
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import add_filament

ACME = {"manufacturer": "Acme", "filaments": [
    {"name": "Dual {color_name}", "material": "PLA", "density": 1.3,
     "weights": [{"weight": 1000, "spool_weight": 140, "spool_type": "cardboard"}],
     "diameters": [1.75], "extruder_temp_range": [190, 230], "bed_temp": 50,
     "colors": [{"name": "Sunrise", "hexes": ["AA0000", "FFEE00"], "finish": "matte",
                 "multi_color_direction": "coaxial"}]},
    {"name": "Matte {color_name}", "material": "PLA", "density": 1.2,
     "weights": [{"weight": 1000, "spool_weight": 140}], "diameters": [1.75],
     "colors": [{"name": "Sapphire Blue", "hex": "0163A6"},
                {"name": "Electric Magenta", "hex": "F05B8F"}]},
]}


def run(*answers, data=ACME):
    """Answers the questions in order; returns the files left and what was printed."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "filaments").mkdir()
        (root / "filaments/acme.json").write_text(json.dumps(data))
        shutil.copy(add_filament.ROOT / "filaments.schema.json", root)
        out = io.StringIO()
        with contextlib.chdir(root), mock.patch.object(add_filament, "ROOT", root), \
                mock.patch("builtins.input", side_effect=answers), \
                contextlib.redirect_stdout(out):
            try:
                add_filament.main()
            except SystemExit as exc:
                print(exc)
        files = {p.name: json.loads(p.read_text()) for p in root.glob("filaments/*.json")}
        return files, out.getvalue()


def test():
    # Found even with a typo, so nothing is added twice.
    files, out = run("acme", "dual sunrize", "y")
    assert files["acme.json"] == ACME and "Dual Sunrise" in out

    # A new line copies the settings; colour names, typos included, become hex.
    files, out = run("acme", "Tri Matte Dual", "1", "n", "Blue-Magenta",
                     "Sapphire Blue, Electric Magneta, #ffee00",
                     "Tri Matte", *[""] * 8, "y")
    line = files["acme.json"]["filaments"][1]
    assert line == {**ACME["filaments"][0], "name": "Tri Matte {color_name}", "colors": [{
        "name": "Blue-Magenta", "hexes": ["0163A6", "F05B8F", "FFEE00"], "finish": "matte",
        "multi_color_direction": "coaxial"}]}, out

    # A new colour of an existing line, refused at the end or when it exists.
    red = ("acme", "Matte Red", "1", "y", "Red", "C01020")
    files, _ = run(*red, "y")
    assert files["acme.json"]["filaments"][1]["colors"][-1] == {"name": "Red", "hex": "C01020"}
    assert run(*red, "n")[0]["acme.json"] == ACME
    files, out = run("acme", "Matte Electric Magenta", "n", "1", "y", "Electric Magenta", "C01020")
    assert files["acme.json"] == ACME and "already in the catalog" in out

    # Spoolman can't add names over 64 characters, so a shorter one is asked for.
    files, out = run("acme", "Matte Red", "1", "y", "R" * 59, "C01020", "R" * 58, "y")
    assert files["acme.json"]["filaments"][1]["colors"][-1]["name"] == "R" * 58, out

    # A new brand from scratch; bad answers are asked again.
    files, out = run("New Brand", "PETG Teal", "Teal", "nonsense", "008080", "-", "PETG",
                     "heavy", "1.27", "1000", "200", "plastic", "", "230-250", "80", "y")
    made = files["newbrand.json"]
    assert made["manufacturer"] == "New Brand" and made["filaments"][0] == {
        "name": "{color_name}", "material": "PETG", "density": 1.27,
        "weights": [{"weight": 1000, "spool_weight": 200, "spool_type": "plastic"}],
        "diameters": [1.75], "extruder_temp_range": [230, 250], "bed_temp": 80,
        "colors": [{"name": "Teal", "hex": "008080"}]}, out


if __name__ == "__main__":
    test()
    print("ok (add_filament)")
