import io
import logging
import threading
from pathlib import Path
from PIL import Image

logger = logging.getLogger("ImageGenerator")

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
CHAMPION_ASSETS_DIR = ASSETS_DIR / "champion"
ICON_ASSETS_DIR = ASSETS_DIR / "icons"
PORTRAIT_SIZE = (120, 120)
ROLE_ICON_SIZE = (int(PORTRAIT_SIZE[0] * 0.35), int(PORTRAIT_SIZE[1] * 0.35))

_ROLE_MAP = {
    "TOP": "Top",
    "JUNGLE": "Jungle",
    "MIDDLE": "Middle",
    "BOTTOM": "Bottom",
    "UTILITY": "Support",
}

_CACHE_LOCK = threading.Lock()
_CHAMPION_INDEX: dict[str, Path] | None = None
_ROLE_ICON_CACHE: dict[str, Image.Image | None] = {}


def _get_champion_index() -> dict[str, Path]:
    global _CHAMPION_INDEX
    with _CACHE_LOCK:
        if _CHAMPION_INDEX is None:
            _CHAMPION_INDEX = {}
            if CHAMPION_ASSETS_DIR.is_dir():
                for entry in CHAMPION_ASSETS_DIR.iterdir():
                    if entry.is_file():
                        _CHAMPION_INDEX[entry.name.lower()] = entry
        return _CHAMPION_INDEX


def reload_champion_index():
    """Pick up icons downloaded since the index was built."""
    global _CHAMPION_INDEX
    with _CACHE_LOCK:
        _CHAMPION_INDEX = None


def _find_champion_asset(champion_name: str | None) -> Path | None:
    if not champion_name:
        return None
    return _get_champion_index().get(f"{champion_name.lower()}.png")


def _get_role_icon(role_file: str) -> Image.Image | None:
    if role_file in _ROLE_ICON_CACHE:
        return _ROLE_ICON_CACHE[role_file]
    with _CACHE_LOCK:
        if role_file in _ROLE_ICON_CACHE:
            return _ROLE_ICON_CACHE[role_file]
        role_path = ICON_ASSETS_DIR / f"{role_file}_icon.png"
        if not role_path.exists():
            _ROLE_ICON_CACHE[role_file] = None
            return None
        with Image.open(role_path) as im:
            role_img = im.convert("RGBA").resize(ROLE_ICON_SIZE, Image.Resampling.LANCZOS)
        _ROLE_ICON_CACHE[role_file] = role_img
        return role_img


def make_champion_with_role_icon(champion_name: str, role: str | None) -> Image.Image:
    """Overlays a role icon onto a champion portrait. Returns a 120x120 PIL Image object."""
    try:
        role_file = _ROLE_MAP.get((role or "").upper())
        champ_path = _find_champion_asset(champion_name)

        if champ_path is not None:
            with Image.open(champ_path) as im:
                base_img = im.convert("RGBA")
            if base_img.size != PORTRAIT_SIZE:
                base_img = base_img.resize(PORTRAIT_SIZE, Image.Resampling.LANCZOS)
        else:
            base_img = Image.new("RGBA", PORTRAIT_SIZE, (40, 40, 40, 255))

        if role_file:
            role_img = _get_role_icon(role_file)
            if role_img is not None:
                offset = (base_img.width - role_img.width, base_img.height - role_img.height)
                base_img.paste(role_img, offset, role_img)

        return base_img

    except Exception:
        logger.exception(f"Image generation failed for {champion_name} ({role})")
        return Image.new("RGBA", PORTRAIT_SIZE, (40, 40, 40, 255))


def _compute_grid_layout(num_images: int) -> list[int]:
    if num_images == 1:
        return [1]
    if num_images == 2:
        return [2]
    if num_images == 3:
        return [2, 1]
    if num_images == 4:
        return [2, 2]
    if num_images == 5:
        return [3, 2]

    max_cols = 3
    rows = []
    remaining = num_images
    while remaining > 0:
        row_count = min(max_cols, remaining)
        rows.append(row_count)
        remaining -= row_count
    return rows


def make_grouped_champion_images(players_data: list[tuple[str, str | None]]) -> io.BytesIO:
    """
    Takes a list of (champion_name, role) tuples.
    Generates their icons and aligns them in a centered grid layout.
    """
    images = [make_champion_with_role_icon(champ_name, role) for champ_name, role in players_data]

    if not images:
        fallback = Image.new("RGBA", PORTRAIT_SIZE, (40, 40, 40, 255))
        out_bytes = io.BytesIO()
        try:
            fallback.save(out_bytes, format="PNG", compress_level=1)
        finally:
            fallback.close()
        out_bytes.seek(0)
        return out_bytes

    combined_img = None
    try:
        num_images = len(images)
        layout = _compute_grid_layout(num_images)

        img_w, img_h = PORTRAIT_SIZE
        max_cols = max(layout)

        canvas_width = max_cols * img_w
        canvas_height = len(layout) * img_h

        combined_img = Image.new("RGBA", (canvas_width, canvas_height))

        img_idx = 0
        for row_idx, row_count in enumerate(layout):
            row_width = row_count * img_w
            start_x = (canvas_width - row_width) // 2
            start_y = row_idx * img_h

            for col_idx in range(row_count):
                if img_idx < num_images:
                    img = images[img_idx]
                    combined_img.paste(img, (start_x + (col_idx * img_w), start_y))
                    img_idx += 1

        out_bytes = io.BytesIO()
        combined_img.save(out_bytes, format="PNG", compress_level=1)
        out_bytes.seek(0)
        return out_bytes
    finally:
        for img in images:
            img.close()
        if combined_img is not None:
            combined_img.close()