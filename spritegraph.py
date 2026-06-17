#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Portable sprite/image indexer for Unity projects and ordinary asset folders.

The tool builds a lightweight JSON index that agents can query before reading
large folders or opening many images. It intentionally avoids Unity Editor APIs
so it can run in any project checkout.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import math
import os
import re
import sys
import time
import warnings
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    from PIL import Image
except Exception as exc:  # pragma: no cover - exercised by users without Pillow
    Image = None
    PIL_IMPORT_ERROR = exc
else:
    PIL_IMPORT_ERROR = None

warnings.filterwarnings("ignore", message=r".*getdata is deprecated.*", category=DeprecationWarning)


VERSION = "0.2.0"
DEFAULT_INDEX = ".spritegraph/spritegraph.json"
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tga", ".tif", ".tiff"}
TEXT_REF_EXTENSIONS = {".prefab", ".unity", ".asset", ".mat", ".controller", ".anim", ".uxml", ".uss", ".cs"}
DEFAULT_EXCLUDES = [
    ".git",
    ".codegraph",
    ".spritegraph",
    "Library",
    "Temp",
    "Obj",
    "Build",
    "Builds",
    "Logs",
    "UserSettings",
    "node_modules",
]
KEYWORDS = {
    "button": ["btn", "button", "anniu", "common_btn"],
    "tab": ["tab", "toggle", "selected", "notselected"],
    "icon": ["icon", "ico"],
    "background": ["bg", "background", "back", "map"],
    "panel": ["panel", "window", "board", "frame"],
    "npc": ["npc", "portrait", "head", "avatar", "role"],
    "currency": ["coin", "gold", "cash", "diamond", "gem", "token", "ticket"],
    "collection": ["collection", "suit", "treasure"],
    "locked": ["lock", "locked", "disabled", "grey", "gray"],
    "upgrade": ["upgrade", "levelup", "up"],
    "close": ["close", "x", "exit"],
    "back": ["back", "return"],
}
COLOR_NAMES = [
    ("red", (220, 55, 55)),
    ("orange", (235, 140, 45)),
    ("yellow", (235, 210, 55)),
    ("green", (70, 180, 80)),
    ("cyan", (60, 190, 210)),
    ("blue", (65, 125, 230)),
    ("purple", (145, 80, 210)),
    ("pink", (225, 95, 175)),
    ("brown", (130, 85, 45)),
    ("black", (25, 25, 25)),
    ("white", (235, 235, 235)),
    ("gray", (130, 130, 130)),
]


def require_pillow() -> None:
    if Image is None:
        raise SystemExit(
            "Pillow is required for spritegraph. Install with: python -m pip install pillow\n"
            f"Import error: {PIL_IMPORT_ERROR}"
        )


def norm_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def is_excluded(path: Path, root: Path, excludes: Sequence[str]) -> bool:
    rel_parts = path.resolve().relative_to(root.resolve()).parts
    for part in rel_parts:
        for pattern in excludes:
            if fnmatch.fnmatch(part, pattern):
                return True
    return False


def iter_files(roots: Sequence[Path], repo_root: Path, excludes: Sequence[str]) -> Iterable[Path]:
    for root in roots:
        if not root.exists():
            continue
        if root.is_file():
            yield root
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            cur = Path(dirpath)
            dirnames[:] = [
                d for d in dirnames
                if not is_excluded(cur / d, repo_root, excludes)
            ]
            for filename in filenames:
                path = cur / filename
                if not is_excluded(path, repo_root, excludes):
                    yield path


def parse_color(value: str) -> Tuple[int, int, int]:
    text = value.strip()
    if text.startswith("#"):
        text = text[1:]
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        raise argparse.ArgumentTypeError("color must be #RRGGBB")
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("color must be #RRGGBB") from exc


def rgb_to_hex(rgb: Sequence[int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(int(rgb[0]), int(rgb[1]), int(rgb[2]))


def color_distance(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)))


def nearest_color_name(rgb: Sequence[int]) -> str:
    best_name = "color"
    best_dist = float("inf")
    for name, target in COLOR_NAMES:
        dist = color_distance(rgb, target)
        if dist < best_dist:
            best_dist = dist
            best_name = name
    return best_name


def tokenize(text: str) -> List[str]:
    return [t for t in re.split(r"[^0-9A-Za-z\u4e00-\u9fff]+", text.lower()) if t]


def read_text(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return path.read_text(encoding=encoding, errors="ignore")
        except Exception:
            continue
    return ""


def parse_meta(meta_path: Path) -> Dict[str, Any]:
    if not meta_path.exists():
        return {}
    text = read_text(meta_path)
    data: Dict[str, Any] = {}
    guid = re.search(r"(?m)^guid:\s*([0-9a-fA-F]+)\s*$", text)
    if guid:
        data["guid"] = guid.group(1)
    mode = re.search(r"(?m)^\s*spriteMode:\s*([0-9]+)", text)
    if mode:
        data["sprite_mode"] = int(mode.group(1))
    ppu = re.search(r"(?m)^\s*spritePixelsToUnits:\s*([0-9.]+)", text)
    if ppu:
        data["pixels_per_unit"] = float(ppu.group(1))
    border = re.search(r"(?m)^\s*spriteBorder:\s*\{x:\s*([0-9.]+),\s*y:\s*([0-9.]+),\s*z:\s*([0-9.]+),\s*w:\s*([0-9.]+)\}", text)
    if border:
        values = [float(border.group(i)) for i in range(1, 5)]
        data["sprite_border"] = values
        data["sliced"] = any(v > 0 for v in values)
    texture_type = re.search(r"(?m)^\s*textureType:\s*([0-9]+)", text)
    if texture_type:
        data["texture_type"] = int(texture_type.group(1))
    return data


def parse_addressables(repo_root: Path, excludes: Sequence[str]) -> Dict[str, List[str]]:
    guid_to_addresses: Dict[str, List[str]] = defaultdict(list)
    candidates = [
        repo_root / "Assets" / "AddressableAssetsData" / "AssetGroups",
        repo_root / "UnityProject",
    ]
    roots = [p for p in candidates if p.exists()]
    for path in iter_files(roots, repo_root, excludes):
        if path.suffix.lower() != ".asset":
            continue
        if "AddressableAssetsData" not in path.as_posix():
            continue
        text = read_text(path)
        if "m_Address" not in text or "m_GUID" not in text:
            continue
        entries = re.finditer(
            r"m_GUID:\s*([0-9a-fA-F]+).*?m_Address:\s*([^\r\n]+)",
            text,
            flags=re.DOTALL,
        )
        for match in entries:
            guid = match.group(1).strip()
            address = match.group(2).strip().strip('"')
            if address and address not in guid_to_addresses[guid]:
                guid_to_addresses[guid].append(address)
    return guid_to_addresses


def alpha_ratio(img: "Image.Image") -> float:
    if "A" not in img.getbands():
        return 0.0
    alpha = img.getchannel("A").resize((64, 64))
    pixels = list(alpha.getdata())
    transparent = sum(1 for p in pixels if p < 8)
    return transparent / float(len(pixels))


def image_histogram(img: "Image.Image") -> List[float]:
    rgb = img.convert("RGBA").resize((64, 64))
    bins = [0] * 64
    total = 0
    for r, g, b, a in rgb.getdata():
        if a < 8:
            continue
        ri = min(3, r // 64)
        gi = min(3, g // 64)
        bi = min(3, b // 64)
        bins[ri * 16 + gi * 4 + bi] += 1
        total += 1
    if total == 0:
        return [0.0] * 64
    return [round(v / total, 6) for v in bins]


def average_color(img: "Image.Image") -> Tuple[int, int, int]:
    rgba = img.convert("RGBA").resize((64, 64))
    total = [0, 0, 0]
    count = 0
    for r, g, b, a in rgba.getdata():
        if a < 8:
            continue
        total[0] += r
        total[1] += g
        total[2] += b
        count += 1
    if count == 0:
        return 0, 0, 0
    return tuple(int(v / count) for v in total)


def dominant_colors(img: "Image.Image", count: int = 5) -> List[str]:
    rgba = img.convert("RGBA").resize((96, 96))
    pixels = [(r, g, b) for r, g, b, a in rgba.getdata() if a >= 8]
    if not pixels:
        return []
    sample = Image.new("RGB", (len(pixels), 1))
    sample.putdata(pixels)
    quantized = sample.quantize(colors=max(1, count), method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette() or []
    color_counts = quantized.getcolors() or []
    ranked = sorted(color_counts, reverse=True)
    result: List[str] = []
    for _, idx in ranked[:count]:
        offset = idx * 3
        if offset + 2 < len(palette):
            result.append(rgb_to_hex(palette[offset:offset + 3]))
    return result


def dhash(img: "Image.Image") -> str:
    gray = img.convert("L").resize((9, 8))
    pixels = list(gray.getdata())
    bits = 0
    for y in range(8):
        for x in range(8):
            left = pixels[y * 9 + x]
            right = pixels[y * 9 + x + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:016x}"


def hamming_hex(a: str, b: str) -> int:
    try:
        return (int(a, 16) ^ int(b, 16)).bit_count()
    except Exception:
        return 64


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(a[i] * b[i] for i in range(min(len(a), len(b))))
    na = math.sqrt(sum(v * v for v in a))
    nb = math.sqrt(sum(v * v for v in b))
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (na * nb)


def infer_tags(path: str, width: int, height: int, alpha: float, colors: List[str], meta: Dict[str, Any]) -> List[str]:
    haystack = path.lower().replace("\\", "/")
    tokens = set(tokenize(haystack))
    tags = set()
    for tag, words in KEYWORDS.items():
        if any(word in haystack or word in tokens for word in words):
            tags.add(tag)
    if alpha > 0.25:
        tags.add("transparent")
    else:
        tags.add("opaque")
    if width >= height * 2.2:
        tags.add("wide")
    elif height >= width * 2.2:
        tags.add("tall")
    elif abs(width - height) <= max(width, height) * 0.12:
        tags.add("square")
    if width >= 900 or height >= 900:
        tags.add("large")
    if width <= 256 and height <= 256:
        tags.add("small")
        tags.add("icon")
    if meta.get("sliced"):
        tags.add("sliced")
        tags.add("button" if "btn" in haystack else "panel")
    for color in colors[:2]:
        tags.add(nearest_color_name(parse_color(color)))
    return sorted(tags)


def build_entry(path: Path, repo_root: Path, guid_to_addresses: Dict[str, List[str]]) -> Optional[Dict[str, Any]]:
    require_pillow()
    try:
        with Image.open(path) as img:
            img.load()
            width, height = img.size
            alpha = alpha_ratio(img)
            avg = average_color(img)
            dom = dominant_colors(img)
            hist = image_histogram(img)
            hash_value = dhash(img)
    except Exception as exc:
        return {
            "path": norm_path(path, repo_root),
            "error": f"image_read_failed: {exc}",
        }

    meta = parse_meta(Path(str(path) + ".meta"))
    rel = norm_path(path, repo_root)
    guid = meta.get("guid")
    meta_path = Path(str(path) + ".meta")
    entry = {
        "path": rel,
        "name": path.stem,
        "ext": path.suffix.lower(),
        "guid": guid,
        "addresses": guid_to_addresses.get(guid, []) if guid else [],
        "width": width,
        "height": height,
        "aspect": round(width / height, 4) if height else 0,
        "alpha_ratio": round(alpha, 4),
        "average_color": rgb_to_hex(avg),
        "dominant_colors": dom,
        "tags": infer_tags(rel, width, height, alpha, dom, meta),
        "dhash": hash_value,
        "histogram64": hist,
        "meta": {k: v for k, v in meta.items() if k != "guid"},
        "modified_utc": int(path.stat().st_mtime),
        "size_bytes": path.stat().st_size,
        "meta_modified_utc": int(meta_path.stat().st_mtime) if meta_path.exists() else 0,
    }
    return entry


def build_references(entries: List[Dict[str, Any]], ref_roots: Sequence[Path], repo_root: Path, excludes: Sequence[str], max_refs: int) -> None:
    guid_map = {e.get("guid"): e for e in entries if e.get("guid")}
    address_map: Dict[str, Dict[str, Any]] = {}
    name_map: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        for address in entry.get("addresses", []):
            if address:
                address_map[address] = entry
        name_map[entry["name"]] = entry

    refs: Dict[str, List[str]] = defaultdict(list)
    for path in iter_files(ref_roots, repo_root, excludes):
        if path.suffix.lower() not in TEXT_REF_EXTENSIONS:
            continue
        text = read_text(path)
        if not text:
            continue
        rel = norm_path(path, repo_root)
        for guid, entry in guid_map.items():
            if guid and guid in text and len(refs[entry["path"]]) < max_refs:
                refs[entry["path"]].append(rel)
        # Address/name matching is intentionally conservative to avoid huge false positives.
        for address, entry in address_map.items():
            if address and len(address) >= 5 and address in text and len(refs[entry["path"]]) < max_refs:
                refs[entry["path"]].append(rel)
        for name, entry in name_map.items():
            if name and len(name) >= 8 and name in text and len(refs[entry["path"]]) < max_refs:
                refs[entry["path"]].append(rel)

    for entry in entries:
        unique = []
        seen = set()
        for ref in refs.get(entry["path"], []):
            if ref not in seen:
                seen.add(ref)
                unique.append(ref)
        entry["references"] = unique
        entry["reference_count"] = len(unique)


def load_index(index_path: Path) -> Dict[str, Any]:
    if not index_path.exists():
        raise SystemExit(f"Index not found: {index_path}. Run: spritegraph build")
    return json.loads(index_path.read_text(encoding="utf-8"))


def save_index(index_path: Path, data: Dict[str, Any]) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def resolve_roots(repo_root: Path, values: Sequence[str]) -> List[Path]:
    return [
        Path(value).resolve() if Path(value).is_absolute() else (repo_root / value).resolve()
        for value in values
    ]


def current_file_signature(path: Path) -> Tuple[int, int, int]:
    meta_path = Path(str(path) + ".meta")
    return (
        int(path.stat().st_mtime),
        path.stat().st_size,
        int(meta_path.stat().st_mtime) if meta_path.exists() else 0,
    )


def entry_signature(entry: Dict[str, Any]) -> Tuple[int, int, int]:
    return (
        int(entry.get("modified_utc", -1)),
        int(entry.get("size_bytes", -1)),
        int(entry.get("meta_modified_utc", -1)),
    )


def image_paths_from_roots(roots: Sequence[Path], repo_root: Path, excludes: Sequence[str]) -> List[Path]:
    return [
        path for path in iter_files(roots, repo_root, excludes)
        if path.suffix.lower() in IMAGE_EXTENSIONS
    ]


def summarize_tags(entries: Sequence[Dict[str, Any]]) -> List[Tuple[str, int]]:
    tags = Counter(tag for entry in entries for tag in entry.get("tags", []))
    return tags.most_common(40)


def score_text(entry: Dict[str, Any], query: str) -> float:
    if not query:
        return 0.0
    terms = tokenize(query)
    if not terms:
        return 0.0
    haystack = " ".join([
        entry.get("path", ""),
        entry.get("name", ""),
        " ".join(entry.get("addresses", [])),
        " ".join(entry.get("tags", [])),
    ]).lower()
    score = 0.0
    for term in terms:
        if term in haystack:
            score += 2.0
        for token in tokenize(haystack):
            if token.startswith(term) or term.startswith(token):
                score += 0.25
    return score


def score_color(entry: Dict[str, Any], target: Optional[Tuple[int, int, int]]) -> float:
    if target is None:
        return 0.0
    colors = [entry.get("average_color")] + entry.get("dominant_colors", [])
    best = float("inf")
    for color in colors:
        if not color:
            continue
        best = min(best, color_distance(parse_color(color), target))
    return max(0.0, 4.0 * (1.0 - min(best, 441.7) / 441.7))


def parse_size(value: Optional[str]) -> Optional[Tuple[int, int]]:
    if not value:
        return None
    match = re.match(r"^(\d+)[xX,](\d+)$", value.strip())
    if not match:
        raise SystemExit("--size must be like 256x128")
    return int(match.group(1)), int(match.group(2))


def score_size(entry: Dict[str, Any], size: Optional[Tuple[int, int]]) -> float:
    if size is None:
        return 0.0
    w, h = size
    ew, eh = entry.get("width", 0), entry.get("height", 0)
    if ew <= 0 or eh <= 0:
        return 0.0
    rel = abs(ew - w) / max(w, ew) + abs(eh - h) / max(h, eh)
    return max(0.0, 4.0 * (1.0 - min(rel, 2.0) / 2.0))


def score_tags(entry: Dict[str, Any], tags: Sequence[str]) -> float:
    if not tags:
        return 0.0
    entry_tags = set(entry.get("tags", []))
    return sum(1.5 for tag in tags if tag in entry_tags)


def print_results(results: Sequence[Tuple[float, Dict[str, Any]]], as_json: bool) -> None:
    if as_json:
        print(json.dumps([
            {"score": round(score, 4), **entry_without_hist(entry)}
            for score, entry in results
        ], ensure_ascii=False, indent=2))
        return
    for score, entry in results:
        addresses = ",".join(entry.get("addresses", [])[:2])
        tags = ",".join(entry.get("tags", [])[:8])
        print(
            f"{score:6.2f}  {entry.get('width')}x{entry.get('height')}  "
            f"{entry.get('average_color')}  {tags:45}  {entry.get('path')}"
            + (f"  addr={addresses}" if addresses else "")
        )


def entry_without_hist(entry: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(entry)
    result.pop("histogram64", None)
    return result


def command_build(args: argparse.Namespace) -> None:
    require_pillow()
    repo_root = Path(args.root).resolve()
    roots = resolve_roots(repo_root, args.include)
    excludes = list(DEFAULT_EXCLUDES) + list(args.exclude)
    started = time.time()
    guid_to_addresses = parse_addressables(repo_root, excludes) if args.addressables else {}
    image_paths = image_paths_from_roots(roots, repo_root, excludes)
    entries: List[Dict[str, Any]] = []
    failed = 0
    for i, path in enumerate(image_paths, 1):
        entry = build_entry(path, repo_root, guid_to_addresses)
        if not entry:
            failed += 1
            continue
        if "error" in entry:
            failed += 1
        else:
            entries.append(entry)
        if args.verbose and (i % 200 == 0 or i == len(image_paths)):
            print(f"indexed {i}/{len(image_paths)}")

    if args.refs:
        ref_roots = resolve_roots(repo_root, args.refs)
        build_references(entries, ref_roots, repo_root, excludes, args.max_refs)

    index = {
        "tool": "spritegraph",
        "version": VERSION,
        "root": repo_root.as_posix(),
        "created_utc": int(time.time()),
        "updated_utc": int(time.time()),
        "include": [norm_path(p, repo_root) for p in roots],
        "refs": [norm_path(p, repo_root) for p in resolve_roots(repo_root, args.refs)] if args.refs else [],
        "exclude": list(args.exclude),
        "addressables": bool(args.addressables),
        "max_refs": args.max_refs,
        "count": len(entries),
        "failed": failed,
        "top_tags": summarize_tags(entries),
        "entries": entries,
    }
    save_index(Path(args.index), index)
    print(f"spritegraph indexed {len(entries)} image(s), failed {failed}, wrote {args.index} in {time.time() - started:.2f}s")


def command_update(args: argparse.Namespace) -> None:
    require_pillow()
    index_path = Path(args.index)
    old_index = load_index(index_path)
    repo_root = Path(args.root or old_index.get("root") or ".").resolve()
    include_values = args.include or old_index.get("include") or ["."]
    refs_values = args.refs if args.refs is not None and len(args.refs) > 0 else old_index.get("refs", [])
    excludes = list(DEFAULT_EXCLUDES) + list(old_index.get("exclude", [])) + list(args.exclude)
    roots = resolve_roots(repo_root, include_values)
    ref_roots = resolve_roots(repo_root, refs_values)
    started = time.time()

    addressables = old_index.get("addressables", True) if args.addressables is None else args.addressables
    guid_to_addresses = parse_addressables(repo_root, excludes) if addressables else {}
    old_by_path = {entry.get("path"): entry for entry in old_index.get("entries", []) if entry.get("path")}
    current_paths = image_paths_from_roots(roots, repo_root, excludes)
    current_rel_paths = set()

    entries: List[Dict[str, Any]] = []
    added = 0
    changed = 0
    reused = 0
    failed = 0

    for i, path in enumerate(current_paths, 1):
        rel = norm_path(path, repo_root)
        current_rel_paths.add(rel)
        old_entry = old_by_path.get(rel)
        if old_entry and entry_signature(old_entry) == current_file_signature(path) and "error" not in old_entry:
            entry = dict(old_entry)
            guid = entry.get("guid")
            entry["addresses"] = guid_to_addresses.get(guid, []) if guid else []
            entry.pop("references", None)
            entry.pop("reference_count", None)
            entries.append(entry)
            reused += 1
        else:
            entry = build_entry(path, repo_root, guid_to_addresses)
            if not entry:
                failed += 1
                continue
            if "error" in entry:
                failed += 1
            else:
                entries.append(entry)
                if old_entry:
                    changed += 1
                else:
                    added += 1
        if args.verbose and (i % 200 == 0 or i == len(current_paths)):
            print(f"updated {i}/{len(current_paths)}")

    removed = len([path for path in old_by_path if path not in current_rel_paths])
    max_refs = args.max_refs if args.max_refs is not None else int(old_index.get("max_refs", 20))
    if ref_roots:
        build_references(entries, ref_roots, repo_root, excludes, max_refs)

    new_index = {
        "tool": "spritegraph",
        "version": VERSION,
        "root": repo_root.as_posix(),
        "created_utc": int(old_index.get("created_utc", time.time())),
        "updated_utc": int(time.time()),
        "include": [norm_path(p, repo_root) for p in roots],
        "refs": [norm_path(p, repo_root) for p in ref_roots],
        "exclude": list(dict.fromkeys(list(old_index.get("exclude", [])) + list(args.exclude))),
        "addressables": bool(addressables),
        "max_refs": max_refs,
        "count": len(entries),
        "failed": failed,
        "top_tags": summarize_tags(entries),
        "entries": entries,
    }
    save_index(index_path, new_index)
    print(
        "spritegraph updated "
        f"{len(entries)} image(s): reused {reused}, added {added}, changed {changed}, "
        f"removed {removed}, failed {failed}, wrote {index_path} in {time.time() - started:.2f}s"
    )


def command_query(args: argparse.Namespace) -> None:
    index = load_index(Path(args.index))
    entries = [e for e in index.get("entries", []) if "error" not in e]
    target_color = parse_color(args.color) if args.color else None
    size = parse_size(args.size)
    tags = [t.strip().lower() for t in args.tag or [] if t.strip()]
    results: List[Tuple[float, Dict[str, Any]]] = []
    for entry in entries:
        if args.path and args.path.lower() not in entry.get("path", "").lower():
            continue
        if tags and not all(tag in entry.get("tags", []) for tag in tags):
            continue
        score = (
            score_text(entry, args.text or "")
            + score_color(entry, target_color)
            + score_size(entry, size)
            + score_tags(entry, tags)
        )
        if args.referenced and entry.get("reference_count", 0) <= 0:
            continue
        if args.unreferenced and entry.get("reference_count", 0) > 0:
            continue
        if score > 0 or args.all:
            results.append((score, entry))
    results.sort(key=lambda item: (item[0], item[1].get("reference_count", 0)), reverse=True)
    print_results(results[:args.limit], args.json)


def build_query_features(path: Path) -> Dict[str, Any]:
    require_pillow()
    with Image.open(path) as img:
        img.load()
        return {
            "width": img.size[0],
            "height": img.size[1],
            "aspect": img.size[0] / img.size[1] if img.size[1] else 0,
            "average_color": rgb_to_hex(average_color(img)),
            "dhash": dhash(img),
            "histogram64": image_histogram(img),
        }


def similarity_score(query: Dict[str, Any], entry: Dict[str, Any]) -> float:
    hamming = hamming_hex(query["dhash"], entry.get("dhash", "0"))
    hash_score = 1.0 - min(hamming, 64) / 64.0
    hist_score = cosine(query["histogram64"], entry.get("histogram64", []))
    aspect_diff = abs(float(query["aspect"]) - float(entry.get("aspect", 0)))
    aspect_score = 1.0 / (1.0 + aspect_diff)
    color_dist = color_distance(parse_color(query["average_color"]), parse_color(entry.get("average_color", "#000000")))
    color_score = 1.0 - min(color_dist, 441.7) / 441.7
    return hash_score * 0.35 + hist_score * 0.35 + aspect_score * 0.15 + color_score * 0.15


def command_similar(args: argparse.Namespace) -> None:
    query = build_query_features(Path(args.image))
    index = load_index(Path(args.index))
    results = []
    for entry in index.get("entries", []):
        if "error" in entry:
            continue
        if Path(entry.get("path", "")).name == Path(args.image).name and not args.include_self:
            continue
        score = similarity_score(query, entry)
        results.append((score, entry))
    results.sort(key=lambda item: item[0], reverse=True)
    print_results(results[:args.limit], args.json)


def command_stats(args: argparse.Namespace) -> None:
    index = load_index(Path(args.index))
    entries = index.get("entries", [])
    print(f"spritegraph {index.get('version')}  root={index.get('root')}")
    print(f"images={index.get('count')}  failed={index.get('failed')}  created_utc={index.get('created_utc')}")
    print("top tags:")
    for tag, count in index.get("top_tags", [])[:args.limit]:
        print(f"  {tag:16} {count}")


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build and query a portable image/sprite index.")
    parser.add_argument("--index", default=DEFAULT_INDEX, help=f"Index path. Default: {DEFAULT_INDEX}")
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="Scan image assets and write an index.")
    build.add_argument("--index", default=argparse.SUPPRESS, help=f"Index path. Default: {DEFAULT_INDEX}")
    build.add_argument("--root", default=".", help="Repository/project root.")
    build.add_argument("--include", action="append", default=[], help="Folder/file to scan. Repeatable. Defaults to root.")
    build.add_argument("--exclude", action="append", default=[], help="Directory name or glob to exclude. Repeatable.")
    build.add_argument("--refs", action="append", default=[], help="Folder to scan for references. Repeatable.")
    build.add_argument("--no-addressables", dest="addressables", action="store_false", help="Skip Addressables group parsing.")
    build.add_argument("--max-refs", type=int, default=20, help="Max reference paths stored per image.")
    build.add_argument("--verbose", action="store_true")
    build.set_defaults(func=command_build)

    update = sub.add_parser("update", help="Incrementally update an existing index.")
    update.add_argument("--index", default=argparse.SUPPRESS, help=f"Index path. Default: {DEFAULT_INDEX}")
    update.add_argument("--root", help="Repository/project root. Defaults to root stored in the index.")
    update.add_argument("--include", action="append", default=[], help="Override scanned folder/file. Repeatable.")
    update.add_argument("--exclude", action="append", default=[], help="Additional directory name or glob to exclude. Repeatable.")
    update.add_argument("--refs", action="append", default=[], help="Override reference scan folder. Repeatable.")
    update.add_argument("--addressables", dest="addressables", action="store_true", default=None, help="Force Addressables parsing.")
    update.add_argument("--no-addressables", dest="addressables", action="store_false", help="Disable Addressables parsing.")
    update.add_argument("--max-refs", type=int, help="Max reference paths stored per image.")
    update.add_argument("--verbose", action="store_true")
    update.set_defaults(func=command_update)

    query = sub.add_parser("query", help="Search indexed images by text, tag, color, size, or references.")
    query.add_argument("--index", default=argparse.SUPPRESS, help=f"Index path. Default: {DEFAULT_INDEX}")
    query.add_argument("text", nargs="?", help="Keyword query over path/name/address/tags.")
    query.add_argument("--tag", action="append", help="Require an inferred tag. Repeatable.")
    query.add_argument("--color", help="Prefer colors near #RRGGBB.")
    query.add_argument("--size", help="Prefer dimensions near WIDTHxHEIGHT.")
    query.add_argument("--path", help="Require path substring.")
    query.add_argument("--referenced", action="store_true", help="Only images with detected references.")
    query.add_argument("--unreferenced", action="store_true", help="Only images without detected references.")
    query.add_argument("--all", action="store_true", help="Return entries even when score is zero.")
    query.add_argument("--limit", type=int, default=20)
    query.add_argument("--json", action="store_true")
    query.set_defaults(func=command_query)

    similar = sub.add_parser("similar", help="Find images visually similar to a query image.")
    similar.add_argument("--index", default=argparse.SUPPRESS, help=f"Index path. Default: {DEFAULT_INDEX}")
    similar.add_argument("image", help="Query image path.")
    similar.add_argument("--include-self", action="store_true")
    similar.add_argument("--limit", type=int, default=20)
    similar.add_argument("--json", action="store_true")
    similar.set_defaults(func=command_similar)

    stats = sub.add_parser("stats", help="Show index summary.")
    stats.add_argument("--index", default=argparse.SUPPRESS, help=f"Index path. Default: {DEFAULT_INDEX}")
    stats.add_argument("--limit", type=int, default=30)
    stats.set_defaults(func=command_stats)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.command == "build" and not args.include:
        args.include = ["."]
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
