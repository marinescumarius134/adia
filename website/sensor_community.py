"""Sensor.Community citizen sensors: the air page's backup while the official data is late.

Romania's official readings reach the page through the European Environment Agency, and that copy has stopped
for weeks at a time (from 23 Nov 2026) while the stations kept measuring. The citizen sensors are current within
minutes, so when the official data is too old, air_job.py uses the median of the citizen sensors in Bucharest
instead, multiplied by a correction factor.

The factor: the cheap sensors read lower than the official instruments. Whenever official data comes in, the job
stores each hour's two city medians (official, and citizen uncorrected), and the factor is official / citizen
summed over the latest PAIR_HOURS of those hours. Until it has MIN_PAIR_HOURS of them, it uses FACTOR, from the
aq-compare app's data (`python -m aqcompare citizen-factor` recomputes that). During a long official gap it keeps
the last factor it had, because no new hours come in.

Data: Sensor.Community (https://sensor.community), free, no key, under the Open Data Commons Database Contents
License 1.0 (any use, including commercial). Only the city median is published, never where a sensor is: most
sensors are at people's homes.

Where the hours come from:
  * the hour now: the live area query (the readings of the last 5 minutes), recorded on every run, also while
    the official data is fine, so the backup has a history when it's needed
  * the earlier hours of today: what earlier runs recorded, kept in a small JSON file (the store) that the
    GitHub workflow carries from run to run in its cache
  * complete days: the daily archive, hourly means of all readings; downloaded once per sensor and day (a day's
    files appear a few hours after midnight UTC), about 13 small files a day

Times are plain UTC, like eea.py's. PM2.5 only: the page's advice is based on it.
"""

from __future__ import annotations

import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from eea import http

LIVE = "https://data.sensor.community/airrohr/v1/filter/area={lat:.4f},{lon:.4f},{km:g}"
ARCHIVE = "https://archive.sensor.community/{day}/{day}_{kind}_sensor_{sid}.csv"
# The starting factor. Bucharest, 19 Oct - 21 Nov 2026 (816 hours): the official stations' median PM2.5 was
# 1.29 times the citizen sensors' median. The gap depends on humidity (about 2x in dry air, about 1.1x in fog), but a factor per humidity
# band did barely better on held-out days, so it is one number. Fitted on 19 Oct - 10 Nov and checked on 10 - 21 Nov
# (272 h): typical error 3.6 µg/m³ instead of 5.6, 46 of 52 smog hours caught instead of 30, 1 false alarm in 220 h.
FACTOR = 1.29
PAIR_HOURS = 30 * 24   # the factor uses the latest 30 days' worth of hours with both medians...
MIN_PAIR_HOURS = 7 * 24  # ...once there are at least 7 days' worth; until then, FACTOR
FACTOR_RANGE = (0.7, 2.0)  # outside this, something is broken: clamp (dry air needs about 2, fog about 1.1)
MIN_SENSORS = 5        # fewer sensors in an hour: no value for that hour
MIN_STATIONS = 5       # official stations needed for an hour's official median (for the factor)
KEEP_DAYS = 9          # the store forgets older hours
ARCHIVE_DAYS = 8       # complete days fetched from the archive (the page's forecast correction looks back 7 days)
ARCHIVE_DELAY_H = 3    # a day's archive files are complete a few hours after midnight UTC
MAX_VALUE = 999        # the SDS011 sensor tops out at 999.9: a fault, not a reading


def _hour(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H")


def _value(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if 0 <= v < MAX_VALUE else None


# ---------------------------------------------------------------- the store: {sensor id: {"2026-12-18T14": µg/m³}}


def load(path: Path) -> dict:
    try:
        store = json.loads(path.read_text(encoding="utf-8"))
        if store.get("version") == 1:
            store.setdefault("pairs", {})   # {"2026-12-18T14": [official median, citizen median]}
            return store
    except (OSError, ValueError):
        pass
    return {"version": 1, "sensors": {}, "hours": {}, "archived": [], "pairs": {}}


def save(store: dict, path: Path, now: datetime) -> None:
    cut = _hour(_plain(now) - timedelta(days=KEEP_DAYS))
    store["hours"] = {sid: kept for sid, h in store["hours"].items() if (kept := {k: v for k, v in h.items() if k >= cut})}
    store["sensors"] = {sid: kind for sid, kind in store["sensors"].items() if sid in store["hours"]}
    store["archived"] = sorted(d for d in store["archived"] if d >= cut[:10])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, separators=(",", ":")), encoding="utf-8")


def _plain(t: datetime) -> datetime:
    return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t


# ---------------------------------------------------------------- fetching


def record_live(store: dict, lat: float, lon: float, radius_km: float) -> int:
    """Add the last 5 minutes' PM2.5 of every outdoor sensor in the circle to the store. Returns the number of sensors."""
    r = http().get(LIVE.format(lat=lat, lon=lon, km=radius_km), timeout=60)
    r.raise_for_status()
    got: dict[tuple[str, str], list[float]] = {}
    for rec in r.json():
        if str(rec.get("location", {}).get("indoor")) == "1":
            continue
        v = next((_value(x.get("value")) for x in rec.get("sensordatavalues", []) if x.get("value_type") == "P2"), None)
        try:
            sid, kind = str(rec["sensor"]["id"]), rec["sensor"]["sensor_type"]["name"].lower()
            t = datetime.strptime(rec["timestamp"], "%Y-%m-%d %H:%M:%S")
        except (KeyError, TypeError, ValueError):
            continue
        if v is None:
            continue
        store["sensors"][sid] = kind
        got.setdefault((sid, _hour(t)), []).append(v)
    for (sid, h), vs in got.items():
        if h[:10] not in store["archived"]:   # an archived day already has the full hourly means
            store["hours"].setdefault(sid, {})[h] = round(sum(vs) / len(vs), 2)
    return len({sid for sid, _ in got})


def _archive_day(sid: str, kind: str, day: date) -> dict[str, float] | None:
    """One sensor's hourly means for one day from the archive; None if there is no file (or it can't be read)."""
    try:
        r = http().get(ARCHIVE.format(day=day.isoformat(), kind=kind, sid=sid), timeout=60)
        if r.status_code != 200:
            return None
        acc: dict[str, list[float]] = {}
        for row in csv.DictReader(io.StringIO(r.text), delimiter=";"):
            v, t = _value(row.get("P2")), row.get("timestamp") or ""
            if v is not None and len(t) >= 13:
                acc.setdefault(t[:13], []).append(v)   # "2026-12-17T00:02:42" -> "2026-12-17T00"
        return {h: round(sum(vs) / len(vs), 2) for h, vs in acc.items()}
    except Exception:   # noqa: BLE001  (a missing day only leaves a gap)
        return None


def backfill(store: dict, now: datetime) -> int:
    """Replace the snapshots of complete days with the archive's hourly means. Returns the number of files read."""
    now = _plain(now)
    days = [d for d in (now.date() - timedelta(days=i) for i in range(1, ARCHIVE_DAYS + 1))
            if d.isoformat() not in store["archived"]
            and now >= datetime(d.year, d.month, d.day) + timedelta(hours=24 + ARCHIVE_DELAY_H)]
    jobs = [(sid, kind, d) for d in days for sid, kind in store["sensors"].items()]
    if not jobs:
        return 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda j: _archive_day(*j), jobs))
    read = 0
    for d in days:
        got = [(sid, hours) for (sid, _, dd), hours in zip(jobs, results) if dd == d and hours]
        for sid, hours in got:
            h = store["hours"].setdefault(sid, {})
            for k in [k for k in h if k.startswith(d.isoformat())]:
                del h[k]
            h.update(hours)
        read += len(got)
        # no file at all yet: try again on a later run, but give up on a day after 2 days
        if got or now >= datetime(d.year, d.month, d.day) + timedelta(days=3):
            store["archived"].append(d.isoformat())
    return read


# ---------------------------------------------------------------- for air_job.py


def readings(store: dict, start: datetime, end: datetime) -> pl.DataFrame:
    """Each sensor's hourly PM2.5 in [start, end): station_id ("sc:<id>"), pollutant, ts (plain UTC), value."""
    a, b = _hour(_plain(start)), _hour(_plain(end))
    rows = [(f"sc:{sid}", "pm25", datetime.strptime(h, "%Y-%m-%dT%H"), v)
            for sid, hours in store["hours"].items() for h, v in hours.items() if a <= h < b]
    return pl.DataFrame(rows, schema={"station_id": pl.Utf8, "pollutant": pl.Utf8, "ts": pl.Datetime("us"), "value": pl.Float64},
                        orient="row")


def _city(meas: pl.DataFrame, min_n: int) -> pl.DataFrame:
    return (meas.group_by("ts").agg(pl.col("value").median().alias("value"), pl.col("station_id").n_unique().alias("n"))
            .filter(pl.col("n") >= min_n).sort("ts"))


def median(meas: pl.DataFrame, factor: float) -> pl.DataFrame:
    """The corrected city median per hour (ts, value, n), only hours with at least MIN_SENSORS sensors."""
    return _city(meas, MIN_SENSORS).with_columns(pl.col("value") * factor)


def learn(store: dict, official: pl.DataFrame, citizen: pl.DataFrame) -> int:
    """Store each hour's official and (uncorrected) citizen city medians, for factor(). Both frames already cleaned;
    official may hold several pollutants. Returns the number of hours with both."""
    o = _city(official.filter(pl.col("pollutant") == "pm25"), MIN_STATIONS).select("ts", pl.col("value").alias("o"))
    c = _city(citizen, MIN_SENSORS).select("ts", pl.col("value").alias("c"))
    both = o.join(c, on="ts")
    # which channel the hour's official values came from ("rnmca", "eea" or "eea+rnmca"): the pages credit it
    via = {} if "via" not in official.columns else dict(
        official.filter(pl.col("pollutant") == "pm25").group_by("ts").agg(pl.col("via").unique().sort().str.join("+")).iter_rows())
    pairs = store.setdefault("pairs", {})
    for t, ov, cv in both.iter_rows():
        pairs[_hour(t)] = [round(ov, 2), round(cv, 2), via.get(t, "eea")]   # later runs overwrite: the archive's hourly means replace snapshots
    store["pairs"] = {k: pairs[k] for k in sorted(pairs)[-PAIR_HOURS:]}   # by count, not age: a long gap keeps the last ones
    return both.height


def factor(store: dict) -> tuple[float, dict | None]:
    """The correction factor now, and what it's based on (None: the starting FACTOR, from the EEA copy's data)."""
    pairs = store.get("pairs", {})
    c = sum(v[1] for v in pairs.values())
    if len(pairs) < MIN_PAIR_HOURS or c <= 0:
        return FACTOR, None
    f = min(max(sum(v[0] for v in pairs.values()) / c, FACTOR_RANGE[0]), FACTOR_RANGE[1])
    iso = lambda h: h + ":00:00Z"  # noqa: E731
    keys = sorted(pairs)
    via = sorted({x for v in pairs.values() for x in (v[2] if len(v) > 2 else "eea").split("+")})   # older pairs: the EEA copy
    return round(f, 2), {"hours": len(pairs), "from": iso(keys[0]), "to": iso(keys[-1]), "via": via}
