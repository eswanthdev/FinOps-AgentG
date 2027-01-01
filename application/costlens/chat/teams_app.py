"""The Teams app package an administrator uploads in Teams: a manifest that names the bot, and two icons. It holds no secret.

  python -m costlens teams-app --app-id <the bot's application id> --site costlens.example.com --out costlens-teams.zip
"""
from __future__ import annotations

import io
import json
import re
import struct
import zipfile
import zlib

VERSION = "1.0.0"
_GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
STARTERS = (("Cost by service this month", "What each service cost so far this month"),
            ("What did we spend yesterday?", "Yesterday's cost and what moved"),
            ("What changed in the last 7 days?", "The services whose cost moved most"))


def _png(size: int, pixel) -> bytes:
    """A PNG of size x size; pixel(x, y) gives (r, g, b, a)."""
    rows = b"".join(b"\x00" + bytes(v for x in range(size) for v in pixel(x, y)) for y in range(size))
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))  # noqa: E731
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")


def _lens(size: int, ink, paper) -> bytes:
    """A lens: a ring with a short handle. `paper` is the background, `ink` the drawing."""
    centre, outer, inner = size * 0.44, size * 0.27, size * 0.19

    def pixel(x, y):
        dx, dy = x + 0.5 - centre, y + 0.5 - centre
        far = (dx * dx + dy * dy) ** 0.5
        along, across = (dx + dy) / 2 ** 0.5, abs(dx - dy) / 2 ** 0.5
        handle = outer <= along <= size * 0.46 and across <= size * 0.045
        return ink if inner <= far <= outer or handle else paper
    return _png(size, pixel)


def manifest(app_id: str, site: str) -> dict:
    if not _GUID.fullmatch(app_id or "") or not _HOST.fullmatch(site or ""):
        raise ValueError("Give the bot's application id and the CostLens address as a host name, for example costlens.example.com.")
    home = f"https://{site}"
    return {
        "$schema": "https://developer.microsoft.com/json-schemas/teams/v1.19/MicrosoftTeams.schema.json",
        "manifestVersion": "1.19", "version": VERSION, "id": app_id,
        "developer": {"name": "CostLens", "websiteUrl": home, "privacyUrl": home, "termsOfUseUrl": home},
        "name": {"short": "CostLens", "full": "CostLens: ask about cloud cost"},
        "description": {"short": "Ask about your cloud cost and get the number, a chart and the reason.",
                        "full": "Ask CostLens about your AWS, Azure and Google Cloud cost in plain words. It answers from the same bill as the CostLens "
                                "website, with one number, a chart and what moved, and a link that opens the same view. It only reads: nothing is "
                                "bought or changed from chat. In a channel, a CostLens administrator connects the channel first."},
        "icons": {"color": "color.png", "outline": "outline.png"}, "accentColor": "#111111",
        "bots": [{"botId": app_id, "scopes": ["personal", "team", "groupChat"], "supportsFiles": False, "isNotificationOnly": False,
                  "commandLists": [{"scopes": ["personal", "team", "groupChat"], "commands": [{"title": t, "description": d} for t, d in STARTERS]}]}],
        "validDomains": [site],
    }


def package(app_id: str, site: str) -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest(app_id, site), indent=2))
        archive.writestr("color.png", _lens(192, (255, 255, 255, 255), (17, 17, 17, 255)))
        archive.writestr("outline.png", _lens(32, (255, 255, 255, 255), (0, 0, 0, 0)))
    return held.getvalue()
