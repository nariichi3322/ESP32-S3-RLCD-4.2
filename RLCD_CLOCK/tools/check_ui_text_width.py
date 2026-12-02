#!/usr/bin/env python3
"""Check usage label widths against the fonts used by the firmware.

Add a budget to ui_text_width_budgets.json with a unique name, catalog id,
font and max_px; optional args may be literals or nested catalog objects with
args, and suffix appends literal text. Use representative runtime values and
the actual label width. Named fonts use montserrat_<size>; body16 follows the
locale's firmware font chain. Run from any directory, optionally with --lvgl.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ("zh-TW", "zh-CN", "en", "ja")


def array(source: str, name: str) -> str:
    match = re.search(r"\b" + re.escape(name) + r"\s*\[\s*\]\s*=\s*\{(.*?)\};", source, re.S)
    if not match:
        raise ValueError(f"missing array {name}")
    return re.sub(r"/\*.*?\*/|//[^\n]*", "", match.group(1), flags=re.S)


def numbers(source: str, name: str) -> list[int]:
    return [int(value, 0) for value in re.findall(r"-?0x[0-9a-fA-F]+|-?\d+", array(source, name))]


class Font:
    def __init__(self, path: Path):
        source = path.read_text(encoding="utf-8")
        self.name = str(path)
        self.widths = [int(x) for x in re.findall(r"\.adv_w\s*=\s*(\d+)", array(source, "glyph_dsc"))]
        self.glyphs = {}
        for item in re.findall(r"\{([^{}]+)\}", array(source, "cmaps")):
            def field(name: str) -> str:
                match = re.search(r"\." + name + r"\s*=\s*(\w+)", item)
                if not match:
                    raise ValueError(f"{path}: missing cmap {name}")
                return match.group(1)
            start, length, gid = (int(field(x), 0) for x in ("range_start", "range_length", "glyph_id_start"))
            kind = field("type")
            if kind == "LV_FONT_FMT_TXT_CMAP_FORMAT0_TINY":
                pairs = ((i, i) for i in range(length))
            elif kind == "LV_FONT_FMT_TXT_CMAP_FORMAT0_FULL":
                offsets = numbers(source, field("glyph_id_ofs_list"))
                if len(offsets) != length:
                    raise ValueError(f"{path}: invalid cmap offsets")
                pairs = enumerate(offsets)
            elif kind == "LV_FONT_FMT_TXT_CMAP_SPARSE_TINY":
                offsets = numbers(source, field("unicode_list"))
                if len(offsets) != int(field("list_length")):
                    raise ValueError(f"{path}: invalid cmap list")
                pairs = ((offset, i) for i, offset in enumerate(offsets))
            else:
                raise ValueError(f"{path}: unsupported cmap {kind}")
            for offset, glyph_offset in pairs:
                self.glyphs[start + offset] = gid + glyph_offset
        self.kern = None
        kern = re.search(r"\.kern_dsc\s*=\s*(\w+|&\w+)", source)
        if not kern:
            raise ValueError(f"{path}: missing kerning descriptor")
        if kern.group(1) != "NULL":
            if kern.group(1) != "&kern_classes":
                raise ValueError(f"{path}: unsupported kerning")
            right_count = re.search(r"\.right_class_cnt\s*=\s*(\d+)", source)
            scale = re.search(r"\.kern_scale\s*=\s*(\d+)", source)
            self.kern = (numbers(source, "kern_left_class_mapping"), numbers(source, "kern_right_class_mapping"), numbers(source, "kern_class_values"), int(right_count.group(1)), int(scale.group(1)))

    def width(self, char: str, next_char: str) -> int | None:
        gid = self.glyphs.get(ord(char))
        if not gid:
            return None
        value = self.widths[gid]
        next_gid = self.glyphs.get(ord(next_char)) if next_char else None
        if self.kern and next_gid:
            left, right, values, count, scale = self.kern
            lclass, rclass = left[gid], right[next_gid]
            if lclass and rclass:
                value += (values[(lclass - 1) * count + rclass - 1] * scale) >> 4
        return (value + 8) >> 4


def render(entry: dict, locale: str, catalog: dict) -> str:
    text = catalog[entry["id"]][locale]
    args = [render(arg, locale, catalog) if isinstance(arg, dict) else arg for arg in entry.get("args", [])]
    if args:
        text = re.sub(r"%l([ud])", r"%\1", text) % tuple(args)
    return text + entry.get("suffix", "")


def measure(text: str, fonts: list, extra: dict | None = None) -> int:
    width = 0
    for i, char in enumerate(text):
        if extra and ord(char) in extra:
            width += extra[ord(char)]
            continue
        next_char = text[i + 1] if i + 1 < len(text) else ""
        for font in fonts:
            value = font.width(char, next_char)
            if value is not None:
                width += value
                break
        else:
            raise ValueError(f"missing glyph U+{ord(char):04X} ({char})")
    return width


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lvgl", type=Path, default=ROOT / "managed_components/lvgl__lvgl")
    parser.add_argument("--allow-missing-lvgl", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    paths = {size: args.lvgl / f"src/font/lv_font_montserrat_{size}.c" for size in (14, 16, 32)}
    paths["simsun"] = args.lvgl / "src/font/lv_font_simsun_16_cjk.c"
    missing = [path for path in paths.values() if not path.is_file()]
    if missing:
        message = "LVGL font sources unavailable: " + ", ".join(map(str, missing)) + "; provide --lvgl <LVGL root>"
        print(message, file=sys.stderr)
        return 0 if args.allow_missing_lvgl else 1
    fonts = {key: Font(path) for key, path in paths.items()}
    zh = Font(ROOT / "main/assets/zh_font_16.c")
    extra_source = (ROOT / "main/assets/ja_font_extra.c").read_text(encoding="utf-8")
    extra = {int(code, 16): int(width) for code, width in re.findall(r"\{\s*0x([0-9A-Fa-f]+)\s*,\s*\d+\s*,\s*\d+\s*,\s*(\d+)\s*,", array(extra_source, "kJaExtraGlyphs"))}
    document = json.loads((ROOT / "tools/ui_text_catalog.json").read_text(encoding="utf-8"))
    catalog = {item["id"]: item for item in document["entries"]}
    budgets = json.loads((ROOT / "tools/ui_text_width_budgets.json").read_text(encoding="utf-8"))
    if args.self_test:
        assert measure("重設於 4小時 59分", [zh, fonts[14]]) == 139
        assert measure("$32.14 / $40.00", [zh, fonts[14]]) == 136
        print("Self-test passed: 139 px, 136 px")
        return 0
    failures = 0
    for entry in budgets:
        for locale in LOCALES:
            text = render(entry, locale, catalog)
            face = entry["font"]
            if face == "body16":
                chain = [zh, fonts[14]] if locale in ("zh-TW", "zh-CN") else ([fonts["simsun"], fonts[16]] if locale == "ja" else [fonts[16]])
                supplemental = extra if locale == "ja" else None
            else:
                chain, supplemental = [fonts[int(face.removeprefix("montserrat_"))]], None
            try:
                width = measure(text, chain, supplemental)
                if width > entry["max_px"]:
                    print(f"{entry['name']}: {locale}: {text!r}: {width} px > {entry['max_px']} px")
                    failures += 1
            except ValueError as exc:
                print(f"{entry['name']}: {locale}: {text!r}: {exc}", file=sys.stderr)
                failures += 1
    if not failures:
        print(f"UI text width check passed: {len(budgets)} budgets, {len(LOCALES)} locales")
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, OSError, IndexError, TypeError) as exc:
        print(f"UI text width check error: {exc}", file=sys.stderr)
        raise SystemExit(1)
