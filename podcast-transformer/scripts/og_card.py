#!/usr/bin/env python3
"""Generate a 1200x630 editorial social-preview card (og-card.png) for an episode.

Matches the render-as-html editorial card design system (warm dot-grid paper,
dual-tone terracotta/ochre ribbon, serif display headline, pill metadata, and a
content-driven right panel: embedded `illo` artwork in a gallery mat, numbered
key takeaways, or an audio waveform + thesis card).

Importable as generate_og_card(package, out_path, public_base="") and runnable
as `python og_card.py <episode_dir> [public_base_url]`.

Pillow is required. macOS ships the Georgia/Helvetica/Menlo fonts this uses; on
other hosts the loader falls back through a candidate list, then Pillow default.
"""
from __future__ import annotations

import base64
import io
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont, ImageOps

# Design-system palette (mirrors assets/podcast-html/artifact.css :root).
PAPER = (250, 246, 239)
PAPER_TINT = (243, 237, 225)
PAPER_CARD = (255, 253, 249)
DOT_COLOR = (224, 217, 204)
INK = (26, 24, 21)
INK_SOFT = (74, 68, 60)
MUTED = (111, 105, 95)
ACCENT = (138, 58, 26)
ACCENT_SOFT = (244, 234, 226)
ACCENT_2 = (194, 144, 26)
RULE = (217, 209, 194)
RULE_SOFT = (235, 228, 214)
SHADOW = (232, 226, 214)

W, H = 1200, 630
MARGIN_X = 56
CONTENT_W = W - 2 * MARGIN_X

# Cap decoded base64 raster artwork size to avoid memory spikes on hostile data.
MAX_ART_B64_CHARS = 12_000_000
_RASTER_DATA_URI_RE = re.compile(
    r"^data:image/(?:png|jpeg|jpg|webp|gif);base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)

SERIF_BOLD = [
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
    "/Library/Fonts/Georgia Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
]
SERIF_REG = [
    "/System/Library/Fonts/Supplemental/Georgia.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    "/Library/Fonts/Georgia.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
]
SERIF_ITALIC = [
    "/System/Library/Fonts/Supplemental/Georgia Italic.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman Italic.ttf",
    "/Library/Fonts/Georgia Italic.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
]
SANS_BOLD = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
SANS_REG = [
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
MONO_BOLD = [
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
]
MONO_REG = [
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Supplemental/Courier New.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]


def _font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont:
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _text_w(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> float:
    return draw.textlength(text, font=font)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = f"{cur} {word}".strip()
        if _text_w(draw, trial, font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _wrap_clamped(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int, max_lines: int
) -> list[str]:
    lines = _wrap(draw, text, font, max_w)
    if len(lines) <= max_lines:
        return lines
    kept = lines[:max_lines]
    # Trim at a clean word boundary so the last line never cuts a word in half.
    words = kept[-1].split()
    while len(words) > 1 and _text_w(draw, " ".join(words).rstrip(".,;:—–- ") + "…", font) > max_w:
        words.pop()
    tail = " ".join(words).rstrip(".,;:—–- ")
    if _text_w(draw, tail + "…", font) <= max_w:
        kept[-1] = tail + "…"
    else:
        kept[-1] = _truncate(draw, tail, font, max_w)
    return kept


def _fit_title(
    draw: ImageDraw.ImageDraw, text: str, max_w: int, max_lines: int = 3
) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    for size in (62, 56, 52, 48, 44):
        font = _font(SERIF_BOLD, size)
        lines = _wrap(draw, text, font, max_w)
        if len(lines) <= max_lines:
            return font, lines
    font = _font(SERIF_BOLD, 42)
    lines = _wrap_clamped(draw, text, font, max_w, max_lines)
    return font, lines


def _draw_tracked(
    draw: ImageDraw.ImageDraw,
    pos: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
    tracking: float,
) -> float:
    x, y = float(pos[0]), float(pos[1])
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += _text_w(draw, ch, font) + tracking
    return x - pos[0]


def _truncate(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> str:
    # Defensive hard cap bounds strings handed to Pillow's text measurement.
    if len(text) > 2000:
        text = text[:2000]
    if _text_w(draw, text, font) <= max_w:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _text_w(draw, text[:mid] + "…", font) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    prefix = text[:lo].rstrip(" ,;:-—–.")
    return (prefix or text[:lo]) + "…"


def _fmt_duration(seconds: Any) -> str:
    try:
        total = int(seconds or 0)
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    h, m = divmod(total // 60, 60)
    return f"{h}H {m}M" if h else f"{m}M"


def _decode_illo_image(illo: Any) -> Image.Image | None:
    if not isinstance(illo, dict):
        return None
    src = str(illo.get("src") or "").strip()
    if not src or len(src) > MAX_ART_B64_CHARS:
        return None
    m = _RASTER_DATA_URI_RE.match(src)
    if not m:
        return None
    try:
        raw = base64.b64decode(m.group(1), validate=True)
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            if im.width < 64 or im.height < 64:
                return None
            return im.convert("RGB")
    except Exception:
        return None


def _draw_dot_grid(draw: ImageDraw.ImageDraw) -> None:
    for y in range(20, H, 24):
        for x in range(18, W, 24):
            draw.ellipse([(x, y), (x + 2, y + 2)], fill=DOT_COLOR)


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    right_x: int,
    y: int,
    label: str,
    font: ImageFont.FreeTypeFont,
    *,
    accent: bool = False,
) -> int:
    pad_x = 13
    pad_y = 6
    tw = int(_text_w(draw, label, font))
    w = tw + pad_x * 2
    h = 28
    x0 = right_x - w
    fill = ACCENT_SOFT if accent else PAPER_CARD
    outline = ACCENT if accent else RULE
    txt_fill = ACCENT if accent else INK_SOFT
    draw.rounded_rectangle([(x0, y), (right_x, y + h)], radius=14, fill=fill, outline=outline, width=1)
    draw.text((x0 + pad_x, y + pad_y), label, font=font, fill=txt_fill)
    return x0 - 10


def _draw_rounded_image(
    canvas: Image.Image, photo: Image.Image, box: tuple[int, int, int, int], radius: int = 10
) -> None:
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    fitted = ImageOps.fit(photo, (w, h), method=Image.Resampling.LANCZOS)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([(0, 0), (w - 1, h - 1)], radius=radius, fill=255)
    canvas.paste(fitted, (x0, y0), mask)


def _draw_panel_shell(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle([(x0 + 4, y0 + 8), (x1 + 4, y1 + 8)], radius=14, fill=SHADOW)
    draw.rounded_rectangle([(x0, y0), (x1, y1)], radius=14, fill=PAPER_CARD, outline=RULE, width=1)


def _clean_takeaways(package: dict[str, Any]) -> list[str]:
    raw = package.get("takeaways")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw[:6]:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = str(item.get("text") or item.get("summary") or "").strip()
        else:
            text = ""
        if text:
            out.append(re.sub(r"\s+", " ", text)[:260])
        if len(out) >= 3:
            break
    return out


def _draw_right_panel(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    package: dict[str, Any],
    illo_img: Image.Image | None,
) -> None:
    px0, py0, px1, py1 = 696, 120, W - MARGIN_X, 534
    panel_w = px1 - px0

    if illo_img is not None:
        illo = package.get("illo") if isinstance(package.get("illo"), dict) else {}
        caption = re.sub(r"\s+", " ", str(illo.get("caption") or "").strip())[:220]
        credit = re.sub(r"\s+", " ", str(illo.get("credit") or "").strip())[:60]
        cap_font = _font(SERIF_ITALIC, 15)
        cred_font = _font(MONO_REG, 12)
        cap_lines = _wrap_clamped(draw, caption, cap_font, panel_w - 32, 2) if caption else []
        footer_h = (len(cap_lines) * 20 + (8 if cap_lines else 0)) + (18 if credit else 0)
        img_h = min(318, (py1 - py0) - 24 - footer_h)
        actual_h = 12 + img_h + (10 + footer_h if footer_h else 0) + 12
        top = py0 + max(0, ((py1 - py0) - actual_h) // 2)
        bot = top + actual_h
        _draw_panel_shell(draw, (px0, top, px1, bot))
        _draw_rounded_image(img, illo_img, (px0 + 12, top + 12, px1 - 12, top + 12 + img_h), radius=9)
        draw.rounded_rectangle(
            [(px0 + 12, top + 12), (px1 - 12, top + 12 + img_h)],
            radius=9,
            outline=RULE_SOFT,
            width=1,
        )
        cy = top + 12 + img_h + 10
        for line in cap_lines:
            draw.text((px0 + 16, cy), line, font=cap_font, fill=INK_SOFT)
            cy += 20
        if credit:
            draw.text((px0 + 16, cy + 4), credit.upper(), font=cred_font, fill=MUTED)
        return

    takeaways = _clean_takeaways(package)
    head_font = _font(MONO_BOLD, 13)
    meta_font = _font(MONO_REG, 13)
    num_font = _font(MONO_BOLD, 14)
    body_font = _font(SANS_REG, 16)

    if len(takeaways) >= 2:
        total_notes = len(package.get("takeaways") or [])
        max_text_w = panel_w - 86
        wrapped = [_wrap_clamped(draw, note, body_font, max_text_w, 3) for note in takeaways]
        content_h = 42 + sum(len(lines) * 22 + 16 for lines in wrapped) + 22
        actual_h = min(py1 - py0, max(230, content_h + 24))
        top = py0 + max(0, ((py1 - py0) - actual_h) // 2)
        bot = top + actual_h
        _draw_panel_shell(draw, (px0, top, px1, bot))
        y = top + 22
        _draw_tracked(draw, (px0 + 24, y), "KEY TAKEAWAYS", head_font, ACCENT, 1.5)
        meta = f"{total_notes} NOTES"
        mw = _text_w(draw, meta, meta_font)
        draw.text((px1 - 24 - mw, y), meta, font=meta_font, fill=MUTED)
        draw.line([(px0 + 24, y + 26), (px1 - 24, y + 26)], fill=RULE_SOFT, width=1)
        y += 42
        for idx, lines in enumerate(wrapped, 1):
            if y > bot - 42:
                break
            draw.text((px0 + 24, y), f"0{idx}", font=num_font, fill=ACCENT)
            for ln in lines:
                draw.text((px0 + 58, y - 1), ln, font=body_font, fill=INK)
                y += 22
            y += 16
        return

    # Fallback: waveform emblem + bottom_line thesis quote.
    _draw_panel_shell(draw, (px0, py0 + 46, px1, py1 - 46))
    top = py0 + 66
    _draw_tracked(draw, (px0 + 24, top), "PODCAST BRIEFING", head_font, ACCENT, 1.5)
    meta = "AUDIO NOTES"
    draw.text((px1 - 24 - _text_w(draw, meta, meta_font), top), meta, font=meta_font, fill=MUTED)
    draw.line([(px0 + 24, top + 26), (px1 - 24, top + 26)], fill=RULE_SOFT, width=1)

    bars = [22, 42, 68, 36, 86, 56, 30, 74, 48, 92, 62, 34, 78, 44, 58, 28, 66]
    cx = px0 + (panel_w - len(bars) * 20) // 2 + 4
    mid_y = top + 96
    for i, bh in enumerate(bars):
        fill = ACCENT_2 if i % 3 == 1 else (ACCENT if i % 2 == 1 else RULE)
        draw.rounded_rectangle(
            [(cx + i * 20, mid_y - bh // 2), (cx + i * 20 + 10, mid_y + bh // 2)],
            radius=5,
            fill=fill,
        )

    bottom_line = re.sub(r"\s+", " ", str(package.get("bottom_line") or "").strip())[:240]
    if bottom_line:
        quote_font = _font(SERIF_ITALIC, 16)
        draw.line([(px0 + 24, mid_y + 62), (px1 - 24, mid_y + 62)], fill=RULE_SOFT, width=1)
        qy = mid_y + 76
        for ln in _wrap_clamped(draw, bottom_line, quote_font, panel_w - 48, 3):
            draw.text((px0 + 24, qy), ln, font=quote_font, fill=INK_SOFT)
            qy += 22


def generate_og_card(package: dict[str, Any], out_path: Path, public_base: str = "") -> Path:
    ep = package.get("episode", {})
    if not isinstance(ep, dict):
        ep = {}
    short_title = re.sub(r"\s+", " ", str(ep.get("short_title") or ep.get("title") or "Untitled episode")).strip()[:300]
    podcast_title = re.sub(r"\s+", " ", str(ep.get("podcast_title") or "Podcast Briefing")).strip()[:200]
    guests = [str(g).strip()[:120] for g in (ep.get("guests") or []) if str(g).strip()][:10]
    hosts = [str(h).strip()[:120] for h in (ep.get("hosts") or []) if str(h).strip()][:10]
    duration = _fmt_duration(ep.get("duration_seconds"))
    published = str(ep.get("published_at") or "").strip()[:10]
    raw_desc = re.sub(
        r"\s+", " ", str(ep.get("description") or package.get("bottom_line") or "").strip()
    )[:360]

    img = Image.new("RGB", (W, H), PAPER)
    draw = ImageDraw.Draw(img)
    _draw_dot_grid(draw)

    # Dual-tone top ribbon.
    split_x = int(W * 0.78)
    draw.rectangle([(0, 0), (split_x, 8)], fill=ACCENT)
    draw.rectangle([(split_x, 0), (W, 8)], fill=ACCENT_2)

    x0, x1 = MARGIN_X, W - MARGIN_X

    # Masthead: tracked kicker on left, pill badges on right.
    kicker_font = _font(MONO_BOLD, 17)
    pill_font = _font(MONO_REG, 13)
    right_cursor = x1
    right_cursor = _draw_pill(draw, right_cursor, 42, "PODCAST BRIEFING", pill_font, accent=True)
    if published and re.match(r"^\d{4}-\d{2}-\d{2}$", published):
        right_cursor = _draw_pill(draw, right_cursor, 42, published, pill_font)
    if duration:
        right_cursor = _draw_pill(draw, right_cursor, 42, duration, pill_font)

    max_kicker_w = max(220, right_cursor - x0 - 20)
    kicker = _truncate(draw, podcast_title.upper(), kicker_font, max_kicker_w)
    _draw_tracked(draw, (x0, 47), kicker, kicker_font, ACCENT, 1.8)
    draw.line([(x0, 88), (x1, 88)], fill=RULE, width=1)

    # Left column editorial typography.
    left_w = 604
    y = 148
    # Short dual-tone rule above title.
    draw.rounded_rectangle([(x0, y), (x0 + 46, y + 5)], radius=2, fill=ACCENT)
    draw.rounded_rectangle([(x0 + 42, y), (x0 + 74, y + 5)], radius=2, fill=ACCENT_2)
    y += 24

    title_font, title_lines = _fit_title(draw, short_title, left_w, max_lines=3)
    title_size = getattr(title_font, "size", 0) or 52
    line_h = int(title_size * 1.12)
    for line in title_lines:
        draw.text((x0, y), line, font=title_font, fill=INK)
        y += line_h
    y += 14

    # Byline (guests + hosts).
    byline_parts: list[str] = []
    if guests:
        byline_parts.append("with " + ", ".join(guests))
    if hosts:
        byline_parts.append(", ".join(hosts))
    if byline_parts:
        byline_font = _font(SANS_BOLD, 21)
        byline = _truncate(draw, "  ·  ".join(byline_parts), byline_font, left_w)
        draw.text((x0, y), byline, font=byline_font, fill=ACCENT)
        y += 34

    # Episode description / dek.
    if raw_desc:
        desc_font = _font(SANS_REG, 20)
        avail_lines = 3 if y < 410 else 2
        for line in _wrap_clamped(draw, raw_desc, desc_font, left_w, avail_lines):
            draw.text((x0, y), line, font=desc_font, fill=INK_SOFT)
            y += 29

    # Right focal panel: illo art -> key takeaways -> waveform + thesis.
    illo_img = _decode_illo_image(package.get("illo"))
    _draw_right_panel(img, draw, package, illo_img)

    # Footer colophon: real package chips on left, domain / mark on right.
    draw.line([(x0, 560), (x1, 560)], fill=RULE, width=1)
    chip_font = _font(MONO_REG, 12)
    chips: list[str] = []
    for key, label in (("takeaways", "TAKEAWAYS"), ("claims", "CLAIMS"), ("chapters", "CHAPTERS"), ("terms", "TERMS")):
        val = package.get(key)
        if isinstance(val, list) and val:
            chips.append(f"{len(val)} {label}")
    if not chips and hosts:
        chips.append(", ".join(hosts).upper()[:28])
    if not chips:
        chips.append("PODCAST NOTES")

    cx = x0
    for chip in chips[:4]:
        tw = int(_text_w(draw, chip, chip_font))
        cw = tw + 18
        draw.rounded_rectangle([(cx, 577), (cx + cw, 601)], radius=5, fill=PAPER_TINT, outline=RULE_SOFT, width=1)
        draw.text((cx + 9, 582), chip, font=chip_font, fill=INK_SOFT)
        cx += cw + 8

    foot_font = _font(MONO_REG, 14)
    domain = urlparse(public_base).netloc or public_base.replace("https://", "").split("/")[0]
    right_label = domain if (domain and not domain.startswith(("localhost", "127."))) else "podcastextract"
    dw = int(_text_w(draw, right_label, foot_font))
    # Clear dot-grid behind brand mark + terracotta square emblem.
    draw.rectangle([(x1 - dw - 24, 578), (x1 + 2, 602)], fill=PAPER)
    draw.rounded_rectangle([(x1 - dw - 18, 586), (x1 - dw - 10, 594)], radius=2, fill=ACCENT)
    draw.text((x1 - dw, 581), right_label, font=foot_font, fill=MUTED)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG", optimize=True)
    return out_path


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("usage: og_card.py <episode_dir> [public_base_url]", file=sys.stderr)
        return 2
    episode_dir = Path(args[0]).resolve()
    public_base = args[1] if len(args) > 1 else ""
    package_path = episode_dir / "final" / "episode.package.json"
    if not package_path.exists():
        print(f"missing {package_path}", file=sys.stderr)
        return 1
    package = json.loads(package_path.read_text(encoding="utf-8"))
    out = generate_og_card(package, episode_dir / "final" / "og-card.png", public_base)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
