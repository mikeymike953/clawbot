"""Live California freeway data from Caltrans PeMS 5-minute aggregates.

The 5-minute feeds are fetched on demand and cached for CACHE_SECONDS. Station
metadata (location, freeway, direction, postmile) comes from vds_config.xml and
is cached for a day.
"""
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

import requests

BASE = "https://pems.dot.ca.gov/feeds"
DISTRICTS = [3, 4, 5, 6, 7, 8, 10, 11, 12]
CACHE_SECONDS = 60
META_SECONDS = 24 * 3600
FREE_FLOW_MPH = 65.0
# Some sensors typed as mainline are really ramp detectors, e.g. "Ashby ave rm-w-fly".
# They stay on the map but are left out of commute times.
RAMP_NAME = re.compile(r"\b(rm|on|off)-[nsew]-", re.I)

# Commutes: freeway + direction, the two ends snapped to the nearest sensor, and
# any distance beyond sensor coverage (estimated at tail_mph).
COMMUTES = [
    {"id": "emeryville-ucsf", "name": "Emeryville to UCSF Mission Bay", "fw": 80, "dir": "W",
     "start": (37.8365, -122.2975), "end": (37.8121, -122.3630),
     "tail_miles": 5.7, "tail_mph": 35,
     "tail_note": "the Emeryville approach, Bay Bridge west span and San Francisco streets have no usable sensors"},
    {"id": "sf-sanjose", "name": "San Francisco to San Jose (US-101)", "fw": 101, "dir": "S",
     "start": (37.7700, -122.4050), "end": (37.3400, -121.8900), "tail_miles": 0, "tail_mph": 35},
    {"id": "oakland-sanjose", "name": "Oakland to San Jose (I-880)", "fw": 880, "dir": "S",
     "start": (37.8000, -122.2800), "end": (37.3400, -121.9000), "tail_miles": 0, "tail_mph": 35},
    {"id": "sacramento-davis", "name": "Sacramento to Davis (I-80)", "fw": 80, "dir": "W",
     "start": (38.5900, -121.4700), "end": (38.5500, -121.7400), "tail_miles": 0, "tail_mph": 35},
    {"id": "sd-oceanside", "name": "San Diego to Oceanside (I-5)", "fw": 5, "dir": "N",
     "start": (32.7200, -117.1600), "end": (33.2000, -117.3600), "tail_miles": 0, "tail_mph": 35},
]
COMMUTES_BY_ID = {c["id"]: c for c in COMMUTES}

_lock = threading.Lock()
_meta = {"t": 0.0, "stations": {}, "totals": {}}
_live = {"t": 0.0, "data": None}
_session = requests.Session()


def _load_meta():
    r = _session.get(f"{BASE}/vds_config.xml", timeout=60, stream=True)
    r.raise_for_status()
    stations, totals, district = {}, {}, None
    for _, el in ET.iterparse(r.raw, events=("start",)):
        if el.tag == "district":
            district = int(el.get("id"))
        elif el.tag == "vds" and el.get("type") == "ML":
            try:
                stations[el.get("id")] = (
                    float(el.get("latitude")), float(el.get("longitude")),
                    int(el.get("freeway_id")), el.get("freeway_dir"),
                    float(el.get("abs_pm")), el.get("name") or "", int(el.get("lanes") or 0), district,
                )
                totals[district] = totals.get(district, 0) + 1
            except (TypeError, ValueError):
                pass
        el.clear()
    return stations, totals


def _load_district(d):
    r = _session.get(f"{BASE}/D{d}/Data/5min/5minagg_latest.txt", timeout=30)
    r.raise_for_status()
    lines = r.text.splitlines()
    return d, lines[0].strip(), lines[1:]


def _build():
    now = time.time()
    if now - _meta["t"] > META_SECONDS or not _meta["stations"]:
        _meta["stations"], _meta["totals"] = _load_meta()
        _meta["t"] = now
    st = _meta["stations"]
    with ThreadPoolExecutor(max_workers=9) as ex:
        results = list(ex.map(_load_district, DISTRICTS))
    stamps, rows = {}, []
    for d, stamp, lines in results:
        stamps[d] = stamp
        for line in lines:
            f = line.split(",")
            # station, flow, occupancy, speed, VMT, VHT, speed, ..., percent observed
            if len(f) < 11 or f[0] not in st or f[3] == "":
                continue
            try:
                flow, occ, sp, obs = float(f[1]), float(f[2]), float(f[3]), float(f[10])
            except ValueError:
                continue
            if obs < 50 or sp <= 0 or sp > 95:
                continue
            lat, lon, fw, dr, pm, name, lanes, dist = st[f[0]]
            rows.append([round(lat, 5), round(lon, 5), round(sp), int(flow), round(occ * 100, 1),
                         fw, dr, pm, name, lanes, dist])
    return {
        "fetched": int(now), "stamps": {str(k): v for k, v in stamps.items()},
        "totals": {str(k): v for k, v in _meta["totals"].items()},
        "cols": ["lat", "lon", "speed", "flow5", "occ", "fw", "dir", "pm", "name", "lanes", "district"],
        "rows": rows,
    }


def get_live():
    """Return the cached snapshot, refreshing it when older than CACHE_SECONDS."""
    with _lock:
        if _live["data"] is None or time.time() - _live["t"] > CACHE_SECONDS:
            try:
                _live["data"] = _build()
                _live["t"] = time.time()
            except Exception:
                if _live["data"] is None:
                    raise  # nothing cached yet; surface the error
                _live["t"] = time.time() - CACHE_SECONDS + 15  # serve stale, retry soon
        return _live["data"]


def _median3(v):
    out = list(v)
    for i in range(1, len(v) - 1):
        out[i] = sorted(v[i - 1:i + 2])[1]
    return out


def _sq(a, b):
    return (a[0] - b[0]) ** 2 + ((a[1] - b[1]) * 0.8) ** 2


def commute_time(snapshot, c):
    """Estimate travel time for one commute from live sensor speeds."""
    pts = [r for r in snapshot["rows"]
           if r[5] == c["fw"] and r[6] == c["dir"] and not RAMP_NAME.search(r[8])]
    result = {"id": c["id"], "name": c["name"], "fw": c["fw"], "dir": c["dir"]}
    if len(pts) < 3:
        return {**result, "ok": False, "reason": "Not enough sensors reporting on this freeway right now."}
    a = min(pts, key=lambda r: _sq((r[0], r[1]), c["start"]))
    b = min(pts, key=lambda r: _sq((r[0], r[1]), c["end"]))
    lo, hi = sorted((a[7], b[7]))
    seg = sorted((r for r in pts if lo <= r[7] <= hi), key=lambda r: r[7])
    if len(seg) < 3:
        return {**result, "ok": False, "reason": "Too few sensors reporting along this route right now."}
    speeds = _median3([r[2] for r in seg])
    minutes = free = 0.0
    biggest_gap = 0.0
    for i in range(1, len(seg)):
        miles = seg[i][7] - seg[i - 1][7]
        biggest_gap = max(biggest_gap, miles)
        v = max(5.0, (speeds[i] + speeds[i - 1]) / 2)
        minutes += miles / v * 60
        free += miles / FREE_FLOW_MPH * 60
    freeway_miles = seg[-1][7] - seg[0][7]
    tail_min = c["tail_miles"] / c["tail_mph"] * 60 if c["tail_miles"] else 0.0
    total = minutes + tail_min
    free_total = free + tail_min
    slowest = min(seg, key=lambda r: r[2])
    return {
        **result, "ok": True,
        "minutes": round(total), "free_flow_minutes": round(free_total),
        "delay_minutes": max(0, round(total - free_total)),
        "sensor_minutes": round(minutes, 1), "sensor_miles": round(freeway_miles, 1),
        "avg_mph": round(freeway_miles / minutes * 60) if minutes else None,
        "sensors": len(seg), "estimated_minutes": round(tail_min), "estimated_miles": c["tail_miles"],
        "estimated_note": c.get("tail_note", ""), "has_gap": biggest_gap > 2.5,
        "slowest": {"name": slowest[8], "mph": slowest[2]},
        "as_of": snapshot["stamps"].get("4") or next(iter(snapshot["stamps"].values()), ""),
    }


def all_commutes():
    snap = get_live()
    return [commute_time(snap, c) for c in COMMUTES]


def text_summary():
    """Plain-text summary for chat replies."""
    out = []
    for r in all_commutes():
        if r["ok"]:
            delay = f" (+{r['delay_minutes']} vs. free flow)" if r["delay_minutes"] >= 2 else " (free flow)"
            out.append(f"{r['name']}: ~{r['minutes']} min{delay}")
        else:
            out.append(f"{r['name']}: no data ({r['reason']})")
    return "\n".join(out)


# ---------------------------------------------------------------- geocoding
_geo_cache = {}
CA_VIEWBOX = "-124.5,42.1,-114.0,32.4"


def geocode(q):
    """Look up a California place or address with OpenStreetMap Nominatim."""
    q = " ".join(q.split())[:120]
    if len(q) < 3:
        return []
    hit = _geo_cache.get(q.lower())
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    r = _session.get(
        "https://nominatim.openstreetmap.org/search",
        params={"q": q, "format": "jsonv2", "limit": 5, "countrycodes": "us",
                "viewbox": CA_VIEWBOX, "bounded": 1},
        headers={"User-Agent": "clawbot-traffic/1.0"}, timeout=10,
    )
    r.raise_for_status()
    out = [{"name": p["display_name"], "lat": float(p["lat"]), "lon": float(p["lon"])} for p in r.json()]
    if len(_geo_cache) > 500:
        _geo_cache.clear()
    _geo_cache[q.lower()] = (time.time(), out)
    return out


# ------------------------------------------------------------ route planner
ACCESS_MPH = 25.0     # driving between a start or end point and the freeway
ACCESS_DETOUR = 1.3   # street distance is longer than the straight line
MAX_ACCESS_MI = 8.0


def _miles(p, q):
    import math
    dy = (q[0] - p[0]) * 69.0
    dx = (q[1] - p[1]) * 69.0 * math.cos(math.radians((p[0] + q[0]) / 2))
    return math.hypot(dx, dy)


def plan_route(snapshot, start, end):
    """Best single-freeway trip between two points, from live sensor speeds.

    Tries every freeway direction with sensors near both ends, adds street time to
    reach and leave the freeway, and returns the fastest. Trips that need two
    freeways, or no freeway, are not handled.
    """
    direct = _miles(start, end)
    if direct < 2:
        return {"ok": False, "reason": "These points are under 2 miles apart. Freeway sensors will not help here."}
    groups = {}
    for r in snapshot["rows"]:
        if not RAMP_NAME.search(r[8]):
            groups.setdefault((r[5], r[6]), []).append(r)
    best = None
    for (fw, d), pts in groups.items():
        if len(pts) < 3:
            continue
        a = min(pts, key=lambda r: _miles(start, (r[0], r[1])))
        b = min(pts, key=lambda r: _miles(end, (r[0], r[1])))
        acc_a, acc_b = _miles(start, (a[0], a[1])), _miles(end, (b[0], b[1]))
        if acc_a > MAX_ACCESS_MI or acc_b > MAX_ACCESS_MI or a is b:
            continue
        dlat, dlon = b[0] - a[0], b[1] - a[1]
        if d in "NS" and (dlat > 0) != (d == "N"):
            continue
        if d in "EW" and (dlon > 0) != (d == "E"):
            continue
        lo, hi = sorted((a[7], b[7]))
        seg = sorted((r for r in pts if lo <= r[7] <= hi), key=lambda r: r[7])
        if len(seg) < 3 or hi - lo < 2:
            continue
        if (a[7] > b[7]):
            seg.reverse()  # order of travel
        speeds = _median3([r[2] for r in seg])
        minutes = free = gap = 0.0
        for i in range(1, len(seg)):
            miles = abs(seg[i][7] - seg[i - 1][7])
            gap = max(gap, miles)
            v = max(5.0, (speeds[i] + speeds[i - 1]) / 2)
            minutes += miles / v * 60
            free += miles / FREE_FLOW_MPH * 60
        access_min = (acc_a + acc_b) * ACCESS_DETOUR / ACCESS_MPH * 60
        total = minutes + access_min
        if best is None or total < best["_total"]:
            slowest = min(seg, key=lambda r: r[2])
            best = {
                "_total": total, "fw": fw, "dir": d,
                "minutes": round(total), "free_flow_minutes": round(free + access_min),
                "delay_minutes": max(0, round(minutes - free)),
                "freeway_miles": round(abs(hi - lo), 1), "freeway_minutes": round(minutes, 1),
                "avg_mph": round(abs(hi - lo) / minutes * 60) if minutes else None,
                "access_minutes": round(access_min), "access_miles": round((acc_a + acc_b) * ACCESS_DETOUR, 1),
                "sensors": len(seg), "has_gap": gap > 2.5,
                "slowest": {"name": slowest[8], "mph": slowest[2]},
                "path": [[r[0], r[1], r[2]] for r in seg],
                "on": [a[0], a[1]], "off": [b[0], b[1]],
            }
    if best is None:
        return {"ok": False, "reason": "No single freeway with live sensors serves both ends of this trip. "
                                       "Try points nearer a freeway, or a trip on one freeway."}
    best.pop("_total")
    best["ok"] = True
    best["direct_miles"] = round(direct, 1)
    best["as_of"] = snapshot["stamps"].get("4") or next(iter(snapshot["stamps"].values()), "")
    return best
