"""Crop team: find and fix bad figure/table crops after asset extraction.

Port of legacy tim_crop / tim_satu / cek_gambar / figfix / dedupe_note, made generic and safer:

1. Deterministic checks (free, always run) on the asset manifest:
   duplicate (perceptual hash), blank, strip (header band / rule line), possibly_cut (the picture touches an
   edge of the crop and the page content continues past that edge).
2. Contact sheets: numbered grids of crops for a vision model (or a human) to look at.
3. Optional vision review (one sheet per call, cached per crop sha256 so a rerun only pays for new crops).
4. Local fixes that never overwrite an original crop:
   duplicate/junk -> ``excluded: true`` (export skips it); cut -> grow the crop on that side until the added band
   is background; text -> shrink the crop to the picture, dropping body-text paragraphs around it.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pymupdf

from .providers import ProviderError, parse_json
from .safeio import atomic_write_json

KINDS = ("duplicate", "blank", "strip", "possibly_cut", "cut", "junk", "text")
SIDES = ("top", "bottom", "left", "right")
_BG = 245          # mean brightness of a band that counts as page background
_STEP = 8.0        # points added per growth step
_MAX_STEPS = 20

REVIEW_PROMPT = """You check picture crops taken from a book. The sheet shows crops, each with a big red number
in its top-left corner. Report ONLY the bad ones:
- cut: part of the picture/diagram/label/table is clearly cut off at an edge (give the side: top|bottom|left|right)
- junk: not book content (running-header band, page-number strip, decoration, blank, logo, rule line)
- text: contains a fair amount of body-text paragraphs that are not the picture's own labels or caption
- duplicate: the same picture as another number on this sheet (give same_as)
A crop with a few labels or a complete table is GOOD. When unsure, treat it as good.
Reply with JSON only: {"bad":[{"n":3,"k":"cut","side":"right"},{"n":7,"k":"duplicate","same_as":5}]}"""


# --------------------------------------------------------------------------- helpers

def _entries(manifest):
    items = manifest.get("assets", manifest) if isinstance(manifest, dict) else manifest
    # Generated table crops are crops too: they must be checked like any figure.
    return [e for e in items
            if e.get("kind", "image") in ("image", "table", "figure", "table_image")]


def _file(entry, asset_dir) -> Path:
    return Path(asset_dir) / entry["file"]


def _gray(path: Path, size: int | None = None):
    pix = pymupdf.Pixmap(str(path))
    if pix.n - pix.alpha != 1:
        pix = pymupdf.Pixmap(pymupdf.csGRAY, pix)
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    w, h = pix.width, pix.height
    data = pix.samples
    if size is None:
        return w, h, list(data)
    out = []
    for y in range(size):
        for x in range(size):
            out.append(data[min(h - 1, y * h // size) * w + min(w - 1, x * w // size)])
    return size, size, out


def ahash(path: Path) -> int:
    """8x8 average hash of a picture (grayscale)."""
    _, _, px = _gray(path, 8)
    avg = sum(px) / len(px)
    bits = 0
    for v in px:
        bits = (bits << 1) | (1 if v >= avg else 0)
    return bits


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def same_picture(a: Path, b: Path) -> bool:
    """Strong duplicate test. A small average hash alone is NOT enough: line drawings on white or on ECG grid
    paper all hash alike (regression 2026-12-14, predecessor book: 59 different ECG figures were excluded as
    duplicates). Duplicate = identical bytes, or same aspect ratio (within 3%) and nearly identical pixels on a
    64x64 grayscale comparison (mean absolute difference < 2 of 255, and no region differing strongly)."""
    if a.read_bytes() == b.read_bytes():
        return True
    wa, ha, _ = _gray(a)
    wb, hb, _ = _gray(b)
    ra, rb = wa / max(ha, 1), wb / max(hb, 1)
    if abs(ra - rb) > 0.03 * max(ra, rb):
        return False
    _, _, pa = _gray(a, 64)
    _, _, pb = _gray(b, 64)
    diffs = [abs(x - y) for x, y in zip(pa, pb)]
    return sum(diffs) / len(diffs) < 2.0 and sum(1 for d in diffs if d > 60) < 0.005 * len(diffs)


def _stddev(values) -> float:
    n = len(values)
    if not n:
        return 0.0
    m = sum(values) / n
    return (sum((v - m) ** 2 for v in values) / n) ** 0.5


def _band(page, rect: pymupdf.Rect):
    """Grayscale samples of a page region (rendered at 1x), or [] when the region is empty."""
    r = rect & page.rect
    if r.is_empty or r.width < 1 or r.height < 1:
        return []
    pix = page.get_pixmap(clip=r, colorspace=pymupdf.csGRAY, alpha=False)
    return list(pix.samples)


def _side_band(bbox: pymupdf.Rect, side: str, inside: bool, width: float = 3.0) -> pymupdf.Rect:
    x0, y0, x1, y1 = bbox
    if side == "top":
        return pymupdf.Rect(x0, y0, x1, y0 + width) if inside else pymupdf.Rect(x0, y0 - width, x1, y0)
    if side == "bottom":
        return pymupdf.Rect(x0, y1 - width, x1, y1) if inside else pymupdf.Rect(x0, y1, x1, y1 + width)
    if side == "left":
        return pymupdf.Rect(x0, y0, x0 + width, y1) if inside else pymupdf.Rect(x0 - width, y0, x0, y1)
    return pymupdf.Rect(x1 - width, y0, x1, y1) if inside else pymupdf.Rect(x1, y0, x1 + width, y1)


def _is_background(samples) -> bool:
    return not samples or (sum(samples) / len(samples) > _BG and min(samples) > 200)


def _text_rects(page) -> list[pymupdf.Rect]:
    return [pymupdf.Rect(b[:4]) for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]


def _cut_sides(page, bbox: pymupdf.Rect) -> list[str]:
    """Sides where the picture touches the crop edge AND non-text content continues outside it."""
    texts = _text_rects(page)
    sides = []
    for side in SIDES:
        inner = _side_band(bbox, side, inside=True)
        outer = _side_band(bbox, side, inside=False)
        if (outer & page.rect).is_empty:
            continue
        if any((outer & t).get_area() > 0.5 * max(outer.get_area(), 1) for t in texts):
            continue                       # what continues is a text paragraph, not the picture
        if not _is_background(_band(page, inner)) and not _is_background(_band(page, outer)):
            sides.append(side)
    return sides


# --------------------------------------------------------------------------- 1. deterministic checks

def deterministic_checks(manifest, asset_dir, source_pdf=None) -> list[dict]:
    findings: list[dict] = []
    seen: list[tuple[int, str]] = []
    pdf = pymupdf.open(str(source_pdf)) if source_pdf else None
    try:
        for e in _entries(manifest):
            path = _file(e, asset_dir)
            if not path.is_file():
                findings.append({"asset_id": e["id"], "kind": "blank", "detail": "file missing"})
                continue
            w, h, px = _gray(path)
            if _stddev(px) < 3:
                findings.append({"asset_id": e["id"], "kind": "blank", "detail": "no visible content"})
                continue
            ratio = w / max(h, 1)
            if ratio > 8 or ratio < 1 / 8:
                findings.append({"asset_id": e["id"], "kind": "strip",
                                 "detail": f"aspect ratio {ratio:.1f}: header band, page-number strip or rule"})
                continue
            hv = ahash(path)
            # the cheap hash only pre-selects candidates; same_picture() decides
            dup = next((sid for sh, sid, sp in seen if _hamming(sh, hv) <= 4 and same_picture(path, sp)), None)
            if dup:
                findings.append({"asset_id": e["id"], "kind": "duplicate", "detail": f"same picture as {dup}",
                                 "same_as": dup})
                continue
            seen.append((hv, e["id"], path))
            if pdf is not None and e.get("page") and e.get("bbox"):
                page = pdf[int(e["page"]) - 1]
                for side in _cut_sides(page, pymupdf.Rect(e["bbox"])):
                    findings.append({"asset_id": e["id"], "kind": "possibly_cut", "side": side,
                                     "detail": f"picture continues past the {side} edge"})
    finally:
        if pdf is not None:
            pdf.close()
    return findings


# --------------------------------------------------------------------------- 2. contact sheets

def make_sheets(manifest, asset_dir, out_dir, per_sheet: int = 16, cell: int = 360) -> list[Path]:
    """Numbered grids (4 columns) of crops; returns sheet paths. Numbers run 1..N across all sheets."""
    entries = [e for e in _entries(manifest) if _file(e, asset_dir).is_file() and not e.get("excluded")]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cols = 4
    sheets: list[Path] = []
    for s in range(0, len(entries), per_sheet):
        group = entries[s:s + per_sheet]
        rows = (len(group) + cols - 1) // cols
        doc = pymupdf.open()
        page = doc.new_page(width=cols * cell, height=rows * cell)
        for i, e in enumerate(group):
            x, y = (i % cols) * cell, (i // cols) * cell
            box = pymupdf.Rect(x + 8, y + 8, x + cell - 8, y + cell - 8)
            page.draw_rect(pymupdf.Rect(x, y, x + cell, y + cell), color=(0.7, 0.7, 0.7), width=1)
            page.insert_image(box, filename=str(_file(e, asset_dir)), keep_proportion=True)
            page.insert_text((x + 10, y + 44), str(s + i + 1), fontsize=40, color=(1, 0, 0), fontname="helv")
        path = out / f"sheet-{len(sheets) + 1:03d}.png"
        page.get_pixmap().save(str(path))
        doc.close()
        sheets.append(path)
    return sheets


# --------------------------------------------------------------------------- 3. vision review (cached)

def _cache_path(asset_dir) -> Path:
    return Path(asset_dir) / ".crop_team_cache.json"


def _load_cache(asset_dir) -> dict:
    p = _cache_path(asset_dir)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


_AI_KIND = {"cut": "cut", "junk": "junk", "text": "text", "duplicate": "duplicate",
            # legacy Indonesian answers are still understood
            "kepotong": "cut", "sampah": "junk", "teks": "text", "dobel": "duplicate"}


def review_with_ai(manifest, asset_dir, provider, model, timeout: int = 300, per_sheet: int = 16) -> list[dict]:
    """Ask a vision model about every crop not yet in the cache. Raises ProviderError('unavailable') when the
    provider cannot take images. Verdicts (including 'good') are cached per crop sha256."""
    cache = _load_cache(asset_dir)
    entries = [e for e in _entries(manifest) if _file(e, asset_dir).is_file() and not e.get("excluded")]
    shas = {e["id"]: _sha(_file(e, asset_dir)) for e in entries}
    todo = [e for e in entries if shas[e["id"]] not in cache]
    findings: list[dict] = []
    if todo:
        tmp = Path(asset_dir) / ".crop_sheets"
        for start in range(0, len(todo), per_sheet):
            group = todo[start:start + per_sheet]
            sheet = make_sheets(group, asset_dir, tmp / f"{start:05d}", per_sheet=per_sheet)[0]
            res = provider.run(model, REVIEW_PROMPT, timeout, images=[sheet])
            data = parse_json(res.text) or {}
            bad = {int(b["n"]): b for b in data.get("bad", []) if isinstance(b, dict) and str(b.get("n", "")).isdigit()}
            for n, e in enumerate(group, 1):
                b = bad.get(n)
                verdict = {"k": "good"}
                if b and _AI_KIND.get(str(b.get("k", "")).lower()):
                    verdict = {"k": _AI_KIND[str(b["k"]).lower()], "side": b.get("side") or b.get("sisi")}
                    same = b.get("same_as", b.get("sama"))
                    if str(same or "").isdigit() and 1 <= int(same) <= len(group):
                        verdict["same_as"] = group[int(same) - 1]["id"]
                cache[shas[e["id"]]] = verdict
        atomic_write_json(_cache_path(asset_dir), cache)
    for e in entries:
        v = cache.get(shas[e["id"]], {"k": "good"})
        if v.get("k") != "good":
            findings.append({"asset_id": e["id"], "kind": v["k"], "side": v.get("side"),
                             "same_as": v.get("same_as"), "detail": "vision review"})
    return findings


# --------------------------------------------------------------------------- 4. local fixes

def _render(page, rect: pymupdf.Rect, dest: Path) -> None:
    page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=rect & page.rect, alpha=False).save(str(dest))


def _fixed_name(entry) -> str:
    stem = Path(entry.get("fixed_from") or entry["file"]).stem
    return f"{stem}-fix.png"


def grow_crop(pdf, entry, asset_dir, side: str) -> bool:
    """Grow the crop on ``side`` by 8 pt per step until the newly added band is background (or the page edge,
    max 20 steps). Writes ``<name>-fix.png``; the original crop is kept."""
    if side not in SIDES or not entry.get("bbox") or not entry.get("page"):
        return False
    page = pdf[int(entry["page"]) - 1]
    r = pymupdf.Rect(entry["bbox"])
    grown = False
    for _ in range(_MAX_STEPS):
        nxt = pymupdf.Rect(r)
        if side == "top":
            nxt.y0 = max(page.rect.y0, r.y0 - _STEP)
        elif side == "bottom":
            nxt.y1 = min(page.rect.y1, r.y1 + _STEP)
        elif side == "left":
            nxt.x0 = max(page.rect.x0, r.x0 - _STEP)
        else:
            nxt.x1 = min(page.rect.x1, r.x1 + _STEP)
        if nxt == r:
            break                                   # page edge
        added = _side_band(nxt, side, inside=True, width=_STEP)
        r = nxt
        grown = True
        if _is_background(_band(page, added)):
            break
    if not grown:
        return False
    name = _fixed_name(entry)
    _render(page, r, Path(asset_dir) / name)
    entry.setdefault("fixed_from", entry["file"])
    entry["file"], entry["bbox"] = name, [round(v, 2) for v in r]
    return True


def shrink_to_picture(pdf, entry, asset_dir) -> bool:
    """Remove body-text paragraphs from a crop: keep the union of the pictures (embedded images and vector
    drawings) inside it, plus the short labels that overlap them."""
    if not entry.get("bbox") or not entry.get("page"):
        return False
    page = pdf[int(entry["page"]) - 1]
    crop = pymupdf.Rect(entry["bbox"])
    parts = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info() if pymupdf.Rect(i["bbox"]).intersects(crop)]
    parts += [d["rect"] for d in page.get_drawings() if d["rect"].intersects(crop) and d["rect"].get_area() > 4]
    if not parts:
        return False
    pic = pymupdf.Rect(parts[0])
    for p in parts[1:]:
        pic |= p
    pic &= crop
    for t in _text_rects(page):
        if t.intersects(pic):                      # labels drawn over the picture stay
            pic |= (t & crop)
    pic = (pic + (-4, -4, 4, 4)) & crop
    if pic.is_empty or pic.get_area() >= 0.95 * crop.get_area():
        return False
    name = _fixed_name(entry)
    _render(page, pic, Path(asset_dir) / name)
    entry.setdefault("fixed_from", entry["file"])
    entry["file"], entry["bbox"] = name, [round(v, 2) for v in pic]
    return True


# --------------------------------------------------------------------------- 5. the team

def run_crop_team(source_pdf, manifest, asset_dir, *, ai=None) -> dict:
    """Check every crop, optionally ask a vision model, apply safe local fixes. ``ai`` is
    ``{"provider": <provider>, "model": str, "timeout": int}`` or None. Returns a report; the manifest
    entries are updated in place (excluded / fixed_from / file / bbox)."""
    entries = {e["id"]: e for e in _entries(manifest)}
    findings = deterministic_checks(manifest, asset_dir, source_pdf)
    ai_error = None
    if ai:
        try:
            findings += review_with_ai(manifest, asset_dir, ai["provider"], ai.get("model") or "default",
                                       int(ai.get("timeout", 300)))
        except ProviderError as e:
            ai_error = str(e)
    applied = {"excluded": 0, "grown": 0, "shrunk": 0}
    pdf = pymupdf.open(str(source_pdf)) if source_pdf and str(source_pdf).lower().endswith(".pdf") else None
    try:
        for f in findings:
            e = entries.get(f["asset_id"])
            if e is None or e.get("excluded"):
                continue
            k = f["kind"]
            if k in ("duplicate", "blank", "strip", "junk"):
                e["excluded"], e["excluded_reason"] = True, k
                applied["excluded"] += 1
            elif k in ("possibly_cut", "cut") and pdf is not None and f.get("side") in SIDES:
                applied["grown"] += grow_crop(pdf, e, asset_dir, f["side"])
            elif k == "text" and pdf is not None:
                applied["shrunk"] += shrink_to_picture(pdf, e, asset_dir)
    finally:
        if pdf is not None:
            pdf.close()
    counts: dict[str, int] = {}
    for f in findings:
        counts[f["kind"]] = counts.get(f["kind"], 0) + 1
    return {"checked": len(entries), "findings": findings, "counts": counts, "applied": applied,
            "ai_error": ai_error}
