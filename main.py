import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

app = FastAPI(title="Musicly! Animated Artwork Proxy")

UPSTREAM_API = "https://artwork.m8tec.top/api/v1/artwork/search"
CACHE_DIR = Path("/cache")
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def find_video_urls(obj: Any) -> list[str]:
    """Rekurencyjnie wyciąga wszystkie linki .m3u8 i .mp4 z odpowiedzi JSON."""
    urls: list[str] = []
    if isinstance(obj, str):
        if obj.startswith("http") and (".m3u8" in obj or ".mp4" in obj):
            urls.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            urls.extend(find_video_urls(v))
    elif isinstance(obj, list):
        for item in obj:
            urls.extend(find_video_urls(item))
    return urls


def pick_tall_url(urls: list[str]) -> str | None:
    """Preferuje pionowy wariant 3:4 (tall) na pełny ekran blokady iOS."""
    for u in urls:
        low = u.lower()
        if any(tag in low for tag in ("tall", "3x4", "portrait", "2048x2732", "1080x1440")):
            return u
    return urls[0] if urls else None


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/mp4")
async def get_tall_mp4(
    artist: str = Query(..., min_length=1),
    album: str = Query(..., min_length=1),
):
    cache_key = hashlib.sha256(f"{artist.lower().strip()}|{album.lower().strip()}".encode()).hexdigest()
    target_file = CACHE_DIR / f"{cache_key}.mp4"

    # 1. Jeśli album był już kiedyś pobrany, zwróć natychmiast z cache
    if target_file.exists() and target_file.stat().st_size > 10_000:
        return FileResponse(target_file, media_type="video/mp4")

    # 2. Pobierz link do animacji z API
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        resp = await client.get(UPSTREAM_API, params={"artist": artist, "album": album})
        if resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Brak animowanej okładki dla tego albumu")
        data = resp.json()

    urls = find_video_urls(data)
    stream_url = pick_tall_url(urls)
    if not stream_url:
        raise HTTPException(status_code=404, detail="Nie znaleziono strumienia wideo w odpowiedzi")

    # 3. Szybki remux .m3u8 -> .mp4 bez rekompresji (trwa < 1s)
    tmp_file = CACHE_DIR / f"{cache_key}.tmp.mp4"
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", stream_url,
        "-c", "copy",
        "-movflags", "+faststart",
        str(tmp_file),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    if result.returncode != 0 or not tmp_file.exists():
        tmp_file.unlink(missing_ok=True)
        raise HTTPException(status_code=502, detail=f"Błąd ffmpeg: {result.stderr[:200]}")

    tmp_file.rename(target_file)
    return FileResponse(target_file, media_type="video/mp4")
