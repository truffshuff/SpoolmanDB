"""Self-check for relink_spoolman. Run with: python3 scripts/test_relink_spoolman.py"""

from relink_spoolman import plan


def entry(id_, name, material="PLA", color="112233", weight=1000, diameter=1.75):
    return {"id": id_, "manufacturer": "Acme", "name": name, "material": material,
            "color_hex": color, "weight": weight, "diameter": diameter}


def filament(number, id_, name, material="PLA", color="112233", weight=1000.0):
    return {"id": number, "external_id": id_, "name": name, "material": material,
            "color_hex": color, "weight": weight, "diameter": 1.75, "vendor": {"name": "Acme"}}


CATALOG = {e["id"]: e for e in [
    entry("matte_red_n", "Matte Red"),
    entry("matte_red_big_n", "Matte Red", weight=3000),
    entry("matte_red_285_n", "Matte Red", diameter=2.85),
    entry("blue_c", "Lite Blue"), entry("blue_p", "Lite Blue"),
    entry("green_gf_c", "HT Green", material="PLA-GF12"),
    entry("black_n", "Black", material="PETG", color="000000"),
    entry("grey_n", "Lite Grey"),
    entry("teal_cf_n", "Teal", material="PLA-CF"), entry("teal_n", "Teal"),
    entry("hf_black_n", "HF Black", material="PETG", color="000000"),
]}


def one(item, kind, confirmed=None, others=()):
    result = plan([item, *others], CATALOG, confirmed or {})
    assert [k for k, v in result.items() if v] == [kind], result
    return result[kind][0]


def test():
    # Old brand names, doubled words and the material in the name don't matter,
    # but weight and diameter have to be the same.
    old = filament(1, "gone_n", "PLA Matte (Formerly Flat™) Matte Red")
    assert one(old, "relink")[1] == "matte_red_n"
    # One product on two spool types: the old ID says which.
    assert one(filament(1, "gone_p", "Acme Lite Blue"), "relink")[1] == "blue_p"
    assert set(one(filament(1, "gone_n", "Lite Blue"), "choose")[1]) == {"blue_c", "blue_p"}

    # A changed material or an extra word is never applied without a yes.
    green = filament(1, "gone_c", "HT Green")
    assert one(green, "choose")[1] == ["green_gf_c"]
    assert one(green, "relink", {"gone_c": "green_gf_c"})[1] == "green_gf_c"
    basic = filament(1, "gone_n", "PETG Basic Black", "PETG", "000000")
    assert one(basic, "choose")[1][0] == "black_n"

    # The same material is suggested before a related one, and gray is grey.
    assert one(filament(1, "gone_n", "Lite Gray"), "relink")[1] == "grey_n"
    assert one(filament(1, "gone_n", "Basic Teal", color="445566"), "choose")[1][0] == "teal_n"

    # Never give two filaments the same ID.
    current = filament(9, "matte_red_n", "Matte Red")
    assert one(old, "taken", others=[current])[2] == 9
    assert one(old, "taken", {"gone_n": "matte_red_n"}, [current])[2] == 9
    twins = [old, filament(2, "gone2_n", "Matte Red")]
    assert len(plan(twins, CATALOG, {})["choose"]) == 2

    one(filament(1, "gone_n", "Orange"), "none")
    # Current IDs and filaments without one are left alone.
    assert not any(plan([current, {**old, "external_id": None}], CATALOG, {}).values())

    for wrong in ({"typo": "black_n"}, {"gone_n": "typo"}):
        try:
            plan([old], CATALOG, wrong)
        except ValueError:
            continue
        raise AssertionError(f"accepted {wrong}")


if __name__ == "__main__":
    test()
    print("ok (relink_spoolman)")
