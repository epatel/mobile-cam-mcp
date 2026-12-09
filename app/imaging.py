"""Image normalisation and QR rendering."""
from __future__ import annotations

import io

import qrcode
from PIL import Image, ImageOps

# Claude downsamples anything larger than ~1568px on the long edge, so there
# is no point storing or sending more than that.
MAX_EDGE = 1568
JPEG_QUALITY = 85


def normalize_photo(data: bytes) -> tuple[bytes, int, int]:
    """Decode an uploaded image, apply EXIF rotation, cap its size and
    re-encode as JPEG. Re-encoding drops all metadata (EXIF GPS etc).

    Raises ValueError if the data is not a decodable image."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:  # noqa: BLE001
        raise ValueError("not an image") from exc
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")
    img.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue(), img.width, img.height


def _qr(url: str) -> qrcode.QRCode:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    return qr


def qr_text(url: str) -> str:
    """QR code drawn with Unicode half blocks: two modules per character
    row, so it stays roughly square in a terminal. Dark-on-light is encoded
    as spaces-on-blocks, which scans on both light and dark backgrounds
    because the quiet zone is drawn too."""
    m = _qr(url).get_matrix()
    if len(m) % 2:
        m.append([False] * len(m[0]))
    # Light modules are drawn (█), dark ones left blank, so the code reads
    # as dark-on-light no matter what the terminal background is.
    chars = {(False, False): "█", (True, False): "▄", (False, True): "▀", (True, True): " "}
    lines = []
    for y in range(0, len(m), 2):
        lines.append("".join(chars[(m[y][x], m[y + 1][x])] for x in range(len(m[y]))))
    return "\n".join(lines)


def qr_png(url: str, box_size: int = 8) -> bytes:
    qr = _qr(url)
    qr.box_size = box_size
    img = qr.make_image(fill_color="black", back_color="white")
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()
