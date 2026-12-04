"""Download a page's images next to its Markdown (curl_cffi + Pillow).

  download(images, folder, referer, limit)  -> {remote url: "images/<name>"} for the images that were saved

Only real pictures are kept: the bytes must open as an image, at least MIN_SIDE pixels on both sides (no icons,
spacers or tracking pixels), at most MAX_BYTES; the same picture twice is saved once (content hash). The page's
address goes along as Referer (many sites refuse hotlinked images without it)."""
import asyncio
import hashlib
import io
from pathlib import Path

import fetch
import safety

MIN_SIDE = 120
MAX_BYTES = 10_000_000
EXT = {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp", "AVIF": ".avif", "BMP": ".bmp", "TIFF": ".tif"}


def _check(data):
    """-> (extension, width, height) when the bytes are a picture worth keeping, else None"""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            fmt = im.format or ""
    except Exception:
        return None
    if w < MIN_SIDE or h < MIN_SIDE or fmt not in EXT:
        return None
    return EXT[fmt], w, h


async def one(url, folder, referer=None, seen=None):
    try:
        safety.check_url(url)
        status, headers, _, body, _ = await fetch.http_get(url, "chrome", accept="image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                                                         referer=referer, max_bytes=MAX_BYTES)
    except Exception:
        return None
    if status != 200 or not body:
        return None
    info = _check(body)
    if not info:
        return None
    digest = hashlib.sha1(body).hexdigest()[:16]
    if seen is not None:
        if digest in seen:
            return seen[digest]
    name = f"{digest}{info[0]}"
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(body)
    if seen is not None:
        seen[digest] = name
    return name


async def download(images, folder, referer=None, limit=8, seen=None):
    """images: [{"url", "alt"}] in order of importance -> {url: file name in folder}"""
    urls = list(dict.fromkeys(i["url"] for i in images if i.get("url")))[: limit * 2]     # some will fail or be too small
    seen = {} if seen is None else seen
    sem = asyncio.Semaphore(4)

    async def go(u):
        async with sem:
            return u, await one(u, folder, referer, seen)
    got, out = await asyncio.gather(*[go(u) for u in urls]), {}
    for u, name in got:
        if name and len(out) < limit:
            out[u] = name
    return out
