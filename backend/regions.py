"""Virtual regions: where a node is drawn on the globe, and how far apart two of them pretend to be.

Nodes on one laptop share one location, so each gets a labelled virtual region by index. Nothing
here is a measured location. With region latency on, the real engine delays each RPC by half the
round trip between the two regions, so propagation has a realistic shape.
"""

from __future__ import annotations

import math
import re
import zlib

# name → (lat, lon)
REGIONS: dict[str, tuple[float, float]] = {
    "us-east": (39.0, -77.5),
    "frankfurt": (50.1, 8.7),
    "singapore": (1.4, 103.8),
    "us-west": (45.6, -121.2),
    "mumbai": (19.1, 72.9),
    "sao-paulo": (-23.5, -46.6),
    "tokyo": (35.7, 139.7),
    "sydney": (-33.9, 151.2),
}
NAMES = tuple(REGIONS)

# Round trips in ms, rounded typical public-cloud figures. Illustrative, not measured here.
_RTT = {
    "us-east": {"us-west": 65, "sao-paulo": 115, "frankfurt": 90, "mumbai": 190}
    | {"singapore": 220, "tokyo": 150, "sydney": 200},
    "us-west": {"sao-paulo": 175, "frankfurt": 145, "mumbai": 220, "singapore": 165}
    | {"tokyo": 100, "sydney": 140},
    "sao-paulo": {"frankfurt": 205, "mumbai": 300, "singapore": 325, "tokyo": 255, "sydney": 310},
    "frankfurt": {"mumbai": 120, "singapore": 160, "tokyo": 225, "sydney": 290},
    "mumbai": {"singapore": 60, "tokyo": 130, "sydney": 150},
    "singapore": {"tokyo": 70, "sydney": 95},
    "tokyo": {"sydney": 105},
}
_LOCAL_RTT = 2
_SPREAD_DEG = 7.0
_GOLDEN_ANGLE = math.pi * (3 - math.sqrt(5))


def _index(name: str) -> int:
    """`peer-7` → 7; any other name → a hash that is stable across processes."""
    match = re.search(r"-(\d+)$", name)
    return int(match[1]) if match else zlib.crc32(name.encode())


def region_of(name: str) -> str:
    return NAMES[_index(name) % len(NAMES)]


def rtt_ms(a: str, b: str) -> float:
    if a == b:
        return _LOCAL_RTT
    return _RTT.get(a, {}).get(b) or _RTT[b][a]


def one_way_ms(peer_a: str, peer_b: str) -> float:
    return rtt_ms(region_of(peer_a), region_of(peer_b)) / 2


def place(name: str, *, remote: bool = False) -> dict[str, str | float]:
    """Region and coordinates for the globe. Same-region nodes fan out on a small spiral; remote
    ones fill the gaps between ours, or `peer-3` here would hide `peer-3` from another process."""
    region = region_of(name)
    lat, lon = REGIONS[region]
    slot = (_index(name) // len(NAMES)) % 12
    slot += 0.5 if remote else 0.0
    radius, angle = _SPREAD_DEG * math.sqrt((slot + 0.5) / 12.5), slot * _GOLDEN_ANGLE
    return {
        "region": region,
        "lat": round(lat + radius * math.sin(angle), 2),
        "lon": round(lon + radius * math.cos(angle) / math.cos(math.radians(lat)), 2),
    }
