"""Generate transparent WebAspi icons (.ico, tray PNG, UI PNG, Chrome extension icons) and neon title PNGs from masters."""
from __future__ import annotations

import sys
from pathlib import Path
from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
SOURCE_DIR = ASSETS_DIR / "source"
UI_ASSETS_DIR = ROOT / "ui" / "assets"
EXT_ICONS_DIR = ROOT / "extension" / "icons"

LOGO_MASTER = SOURCE_DIR / "logo_master.jpg"
TITLE_MASTER = SOURCE_DIR / "title_master.jpg"


def build_logo_master(master_path: Path = LOGO_MASTER, out_size: int = 512) -> Image.Image:
    """Crop the exact centered glass squircle from logo_master.jpg and apply a 4x supersampled transparent alpha mask."""
    im = Image.open(master_path).convert("RGBA")
    w, h = im.size
    if (w, h) == (2000, 2000):
        # Exact glass bezel bounds verified on 2000x2000 master: [388, 388, 1612, 1612] (1224x1224)
        crop_box = (388, 388, 1612, 1612)
        radius_ratio = 256.0 / 1224.0
    else:
        # Generic fallback: center 62% square crop
        side = int(min(w, h) * 0.62)
        x0 = (w - side) // 2
        y0 = (h - side) // 2
        crop_box = (x0, y0, x0 + side, y0 + side)
        radius_ratio = 0.21

    cropped = im.crop(crop_box)
    # 4x supersampled rounded-rectangle alpha mask for crisp anti-aliased transparent corners
    ss = 4
    ms = out_size * ss
    pad = int(ms * 0.025)
    inner = ms - 2 * pad
    radius = int(inner * radius_ratio)

    # Fit cropped squircle into inner canvas so small sizes have balanced breathing margin (matches Win11/Chrome guidelines)
    canvas = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    inner_px = out_size - 2 * int(out_size * 0.025)
    resized = cropped.resize((inner_px, inner_px), Image.Resampling.LANCZOS)

    mask_hi = Image.new("L", (ms, ms), 0)
    draw = ImageDraw.Draw(mask_hi)
    draw.rounded_rectangle([pad, pad, ms - pad - 1, ms - pad - 1], radius=radius, fill=255)
    mask = mask_hi.resize((out_size, out_size), Image.Resampling.LANCZOS)

    offset = (out_size - inner_px) // 2
    full_img = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    full_img.paste(resized, (offset, offset))
    canvas.paste(full_img, (0, 0), mask)
    return canvas


def build_title_master(master_path: Path = TITLE_MASTER) -> Image.Image:
    """Extract the 'WEB-ASPI' neon title from its dark background into a clean RGBA transparent banner."""
    im = Image.open(master_path).convert("RGB")
    w, h = im.size
    bg = im.getpixel((10, 10))

    # Restrict to center horizontal band to exclude any faint bottom-corner artifacts
    if (w, h) == (2000, 2000):
        band = im.crop((160, 760, 1840, 1240))
    else:
        band = im

    bw, bh = band.size
    rgba = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    src_px = band.load()
    dst_px = rgba.load()

    bg_r, bg_g, bg_b = bg
    low_thr = 34.0
    high_thr = 175.0
    span = high_thr - low_thr

    for y in range(bh):
        for x in range(bw):
            r, g, b = src_px[x, y]
            dr = max(0, r - bg_r)
            dg = max(0, g - bg_g)
            db = max(0, b - bg_b)
            # Peak channel delta keeps vivid neon letters opaque while suppressing faint JPEG haze
            peak = max(dr, dg, db)
            if peak <= low_thr:
                continue
            t = min(1.0, (peak - low_thr) / span)
            # Steeper gamma keeps a tight crisp neon glow without cloudy halo
            alpha_f = pow(t, 1.35)
            a = int(round(alpha_f * 255))
            if a <= 2:
                continue
            inv = 1.0 / max(alpha_f, 0.28)
            nr = min(255, int(round(dr * inv)))
            ng = min(255, int(round(dg * inv)))
            nb = min(255, int(round(db * inv)))
            dst_px[x, y] = (nr, ng, nb, a)

    # Tight crop around visible alpha > 24 with compact padding so title fills sidebar height cleanly
    alpha_band = rgba.getchannel("A")
    bbox = alpha_band.point(lambda v: 255 if v > 24 else 0).getbbox()
    if bbox:
        pad_x = 14
        pad_y = 10
        x0 = max(0, bbox[0] - pad_x)
        y0 = max(0, bbox[1] - pad_y)
        x1 = min(bw, bbox[2] + pad_x)
        y1 = min(bh, bbox[3] + pad_y)
        rgba = rgba.crop((x0, y0, x1, y1))

    return rgba


def _resize_by_width(im: Image.Image, target_w: int) -> Image.Image:
    w, h = im.size
    if w <= target_w:
        return im.copy()
    target_h = max(1, int(round(h * (target_w / w))))
    return im.resize((target_w, target_h), Image.Resampling.LANCZOS)


def generate_preview_sheet(logo: Image.Image, title: Image.Image, out_path: Path) -> None:
    """Create a dark+light visual QA sheet showing all exported icon sizes and the sidebar brand lockup."""
    sheet = Image.new("RGB", (920, 440), (11, 15, 23))
    draw = ImageDraw.Draw(sheet)

    # Left half: dark theme (#121826); Right half: light Windows theme (#f1f5f9)
    draw.rectangle([0, 0, 460, 440], fill=(18, 24, 38))
    draw.rectangle([460, 0, 920, 440], fill=(241, 245, 249))

    # Draw icons at 128, 48, 32, 16 on both backgrounds
    sizes = (128, 48, 32, 16)
    for half_x in (24, 484):
        cx = half_x
        for s in sizes:
            icon = logo.resize((s, s), Image.Resampling.LANCZOS)
            sheet.paste(icon, (cx, 36 + (128 - s) // 2), icon)
            cx += s + 24

    # Draw simulated WebAspi sidebar lockup (252px wide panel) on dark half
    draw.rounded_rectangle([24, 210, 276, 286], radius=12, fill=(18, 24, 38), outline=(36, 48, 71), width=1)
    side_logo = logo.resize((42, 42), Image.Resampling.LANCZOS)
    sheet.paste(side_logo, (38, 227), side_logo)
    side_title = _resize_by_width(title, 168)
    sheet.paste(side_title, (90, 227), side_title)

    # Draw full-width title preview on dark bottom
    big_title = _resize_by_width(title, 410)
    sheet.paste(big_title, (24, 320), big_title)

    # Draw popup header preview on right-bottom dark card
    draw.rounded_rectangle([484, 210, 824, 278], radius=10, fill=(18, 24, 38), outline=(36, 48, 71), width=1)
    pop_logo = logo.resize((32, 32), Image.Resampling.LANCZOS)
    sheet.paste(pop_logo, (498, 228), pop_logo)
    pop_title = _resize_by_width(title, 130)
    sheet.paste(pop_title, (538, 226), pop_title)

    sheet.save(out_path, format="PNG")


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    UI_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    EXT_ICONS_DIR.mkdir(parents=True, exist_ok=True)

    logo = build_logo_master(LOGO_MASTER, out_size=512)
    title = build_title_master(TITLE_MASTER)

    # 1. Windows multi-size .ico + master PNGs
    ico_path = ASSETS_DIR / "webaspi.ico"
    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    logo.save(ico_path, format="ICO", sizes=ico_sizes)
    logo.save(ASSETS_DIR / "webaspi_logo.png", format="PNG")
    logo.resize((64, 64), Image.Resampling.LANCZOS).save(ASSETS_DIR / "webaspi_tray.png", format="PNG")

    # 2. Title masters
    _resize_by_width(title, 900).save(ASSETS_DIR / "webaspi_title.png", format="PNG")

    # 3. Desktop UI assets
    logo.resize((128, 128), Image.Resampling.LANCZOS).save(UI_ASSETS_DIR / "logo.png", format="PNG")
    _resize_by_width(title, 480).save(UI_ASSETS_DIR / "title.png", format="PNG")

    # 4. Chrome/Edge extension icons & popup title
    for s in (16, 32, 48, 128):
        logo.resize((s, s), Image.Resampling.LANCZOS).save(EXT_ICONS_DIR / f"icon{s}.png", format="PNG")
    _resize_by_width(title, 320).save(EXT_ICONS_DIR / "title.png", format="PNG")

    if "--preview" in sys.argv:
        idx = sys.argv.index("--preview")
        preview_out = Path(sys.argv[idx + 1]) if idx + 1 < len(sys.argv) else ASSETS_DIR / "brand_preview.png"
        generate_preview_sheet(logo, title, preview_out)
        print(f"Generated preview sheet: {preview_out}")

    print(
        f"Generated branding assets: {ico_path}, {ASSETS_DIR / 'webaspi_tray.png'}, "
        f"{UI_ASSETS_DIR}, and {EXT_ICONS_DIR}"
    )


if __name__ == "__main__":
    main()
