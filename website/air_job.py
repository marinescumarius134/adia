"""Hourly data for the "Aerul de lângă tine" page: writes data/air.json.

Sources (all free for this use, with credit on the page):
  * now:      official stations of Romania's national air-quality monitoring network (RNMCA), straight from
              its API (rnmca.py; a personal account, login in the GitHub secrets). The newest hours are raw,
              older ones validated by the county agency. The terms ask every page to say: source RNMCA,
              obtained free through the API, informative and unofficial; the pages do (air.json official_via).
  * 2nd:      the same stations through the European Environment Agency (eea.py, CC BY, provisional values),
              only when RNMCA is late or fails. Its copy stopped on 23 Nov 2026.
  * backup:   when the newest official reading is over OFFICIAL_MAX_AGE_H old, the corrected median of the
              Sensor.Community citizen sensors (DbCL 1.0) instead; see sensor_community.py. The page says so.
  * forecast: FMI SILAM Europe air-quality forecast (CC BY 4.0), one point per area, from FMI's
              public THREDDS server (no account).

The browser does the rest: it finds the visitor's spot, weights the nearby stations by distance
and starts the forecast from that local reading. Nothing about the visitor is sent anywhere.

    python air_job.py                    # write data/air.json
    python air_job.py --refresh-stations # rebuild data/stations.json (needs the aq-compare app next to this folder)
    python air_job.py --source citizen   # test the backup even while the official data is fine
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import polars as pl

import eea
import rnmca
import sensor_community
from eea import http

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
STATIONS = DATA / "stations.json"
STORE = HERE / "cache" / "sensor_community.json"   # the citizen sensors' recent hours; the workflow keeps it between runs
OFFICIAL_MAX_AGE_H = 4   # newest official reading older than this: use the citizen sensors (the page warns from 4 h too)
SILAM = "https://thredds.silam.fmi.fi/thredds/ncss/grid/silam_europe_v6_1/silam_europe_v6_1_best.ncd"
SILAM_VARS = {"pm25": "cnc_PM2_5", "pm10": "cnc_PM10"}
NOMINATIM = "https://nominatim.openstreetmap.org/reverse"
PAST_H, AHEAD_H = 48, 48  # hours of readings sent to the page, hours of forecast after the latest reading
SCALE_H = 7 * 24  # the forecast is compared with the stations over this many hours
LABELS = {"bucharest": "București"}
# The page's own limits, µg/m³: [good up to, smog above]. PM2.5 25 is the alert level used everywhere
# in the project. PM10 is the fallback when no PM2.5 station reports; hourly PM2.5 is about 0.78 x PM10
# at the Bucharest stations, so PM10 20 / 30 is close to PM2.5 15 / 25.
LIMITS = {"pm25": [15, 25], "pm10": [20, 30]}
TYPES = {"traffic": "traffic", "background": "background", "industrial": "industrial"}
# The area covered: centre and radius in km (the same as the analysis app's config.toml). Bucharest only.
AREAS = [
    {"name": "bucharest", "lat": 44.4268, "lon": 26.1025, "radius_km": 15.0},
]
# European Air Quality Index, revised hourly bands (EEA): [(upper limit µg/m³, level), ...]
EAQI = {
    "pm25": [(5, "Good"), (15, "Fair"), (50, "Moderate"), (90, "Poor"), (140, "Very poor"), (math.inf, "Extremely poor")],
    "pm10": [(15, "Good"), (45, "Fair"), (120, "Moderate"), (195, "Poor"), (270, "Very poor"), (math.inf, "Extremely poor")],
}


# ---------------------------------------------------------------- station list


def _place(lat: float, lon: float) -> str | None:
    """Neighbourhood name from OpenStreetMap (Nominatim), e.g. 'Drumul Taberei'."""
    r = http().get(NOMINATIM, params=dict(format="jsonv2", lat=lat, lon=lon, zoom=14, addressdetails=1), timeout=30)
    if not r.ok:
        return None
    a = r.json().get("address", {})
    name = next((a[k] for k in ("suburb", "quarter", "neighbourhood", "village", "town", "city_district") if a.get(k)), None)
    # OpenStreetMap sometimes has the old cedilla letters; Romanian uses the comma-below ones
    return name.translate(str.maketrans("şţŞŢ", "șțȘȚ")) if name else None


def refresh_stations() -> None:
    """Official stations per area from the analysis app's station list (run `python -m aqcompare discover` first).

    Only run on the computer that has the aq-compare app next to this folder; the hourly job doesn't need it.
    """
    sys.path.insert(0, str(HERE.parent / "aq-compare"))
    from aqcompare.common import load_stations

    old = {r["code"]: r for r in json.loads(STATIONS.read_text(encoding="utf-8"))} if STATIONS.exists() else {}
    rows = []
    covered = {a["name"] for a in AREAS}
    for s in load_stations().filter((pl.col("source") == "eea") & pl.col("area").is_in(list(covered))).iter_rows(named=True):
        code = json.loads(s["extra"])["code"]
        kind, pollutants = (s["info"].split(";") + [""])[:2]
        place = old.get(code, {}).get("place")
        if place is None:
            place = _place(s["lat"], s["lon"])
            time.sleep(1.1)  # Nominatim allows one request per second
        # rnmca: the station's code in the RNMCA API ("B-5"), set by hand from the names and checked against the
        # coordinates on 23 Dec 2026; a new station needs one added, or it only gets EEA data
        rows.append(dict(code=code, rnmca=old.get(code, {}).get("rnmca"), name=s["name"], place=place,
                         lat=round(s["lat"], 5), lon=round(s["lon"], 5), area=s["area"],
                         type=next((v for k, v in TYPES.items() if k in kind), "other"),
                         pm25="PM2.5" in pollutants, pm10="PM10" in pollutants))
    DATA.mkdir(exist_ok=True)
    STATIONS.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {len(rows)} stations to {STATIONS}")


# ---------------------------------------------------------------- quality control


def clean(meas: pl.DataFrame, area_of: dict[str, str]) -> tuple[pl.DataFrame, dict[str, int]]:
    """Drop readings that are very likely wrong. The newest values are raw: the network hasn't checked them yet.
    The same rules apply to the citizen sensors. area_of: station_id -> area name.

    * zero or negative: below what the instruments can resolve, or a fault
    * stuck: the same value 6 hours or more in a row
    * spike: more than 3x the median of the area's other stations that hour, plus 30 µg/m³
    """
    df = meas.with_columns(pl.col("station_id").replace_strict(area_of, default=None).alias("area")).sort("station_id", "pollutant", "ts")
    n0 = df.height
    df = df.filter(pl.col("value") > 0)
    dropped = {"zero_or_negative": n0 - df.height}

    run = (pl.col("value") != pl.col("value").shift(1)).fill_null(True).cum_sum().over("station_id", "pollutant")
    df = df.with_columns(run.alias("run"))
    df = df.with_columns(pl.len().over("station_id", "pollutant", "run").alias("run_len"))
    n1 = df.height
    df = df.filter(pl.col("run_len") < 6).drop("run", "run_len")
    dropped["stuck"] = n1 - df.height

    hourly = df.group_by("area", "pollutant", "ts").agg(pl.col("value").median().alias("med"), pl.len().alias("n"))
    df = df.join(hourly, on=["area", "pollutant", "ts"], how="left")
    spike = (pl.col("n") >= 3) & (pl.col("value") > 3 * pl.col("med") + 30)
    n2 = df.height
    df = df.filter(~spike).drop("med", "n", "area")
    dropped["spike"] = n2 - df.height
    return df, dropped


# ---------------------------------------------------------------- forecast


def silam(lat: float, lon: float, start: datetime, end: datetime) -> dict[str, list]:
    """Hourly SILAM forecast in µg/m³ at one point, {pollutant: [(ts, value), ...]}; times are plain UTC."""
    params = [("var", v) for v in SILAM_VARS.values()] + [
        ("latitude", f"{lat:.3f}"), ("longitude", f"{lon:.3f}"), ("vertCoord", "12.5"), ("accept", "csv"),
        ("time_start", start.strftime("%Y-%m-%dT%H:%M:%SZ")), ("time_end", end.strftime("%Y-%m-%dT%H:%M:%SZ")),
    ]
    r = http().get(SILAM, params=params, timeout=120)
    r.raise_for_status()
    df = pl.read_csv(io.StringIO(r.text))
    ts = df[df.columns[0]].str.strip_chars_end("Z").str.to_datetime("%Y-%m-%dT%H:%M:%S").dt.cast_time_unit("us")
    out = {}
    for p, var in SILAM_VARS.items():
        col = next((c for c in df.columns if c.startswith(var + "[")), None)
        if col is not None:
            out[p] = list(zip(ts.to_list(), (df[col] * 1e9).to_list()))  # kg/m³ -> µg/m³
    return out


def series(points: list[tuple[datetime, float]] | pl.DataFrame, axis: list[datetime]) -> list[float | None]:
    """Values on the hour axis, None where missing, rounded to 0.1."""
    if isinstance(points, pl.DataFrame):
        points = list(zip(points["ts"].to_list(), points["value"].to_list()))
    by_ts = {t: v for t, v in points if v is not None and math.isfinite(v)}
    return [round(by_ts[t], 1) if t in by_ts else None for t in axis]


def bias(obs_median: dict[datetime, float], forecast: list[tuple[datetime, float]]) -> float:
    """Typical gap between the stations and SILAM over the last week (median of station median - SILAM), in µg/m³.

    Added, not multiplied: over the last 30 days SILAM's level was right on average (x0.97), but in a
    clean week its small values can be 40% low, and a multiplier would then inflate the next smog
    episode by the same 40%. Limited to +-10 µg/m³.
    """
    gaps = [obs_median[t] - v for t, v in forecast if t in obs_median and v is not None and math.isfinite(v)]
    if len(gaps) < 48:
        return 0.0
    return round(min(max(float(np.median(gaps)), -10.0), 10.0), 1)


# ---------------------------------------------------------------- main


def newest_hour(meas: pl.DataFrame, n_stations: int) -> datetime:
    """The newest hour with at least half of the stations reporting (or simply the newest, if none has that many)."""
    per_hour = meas.group_by("ts").agg(pl.col("station_id").n_unique().alias("n"))
    ok = per_hour.filter(pl.col("n") >= max(1, n_stations / 2))
    return (ok if ok.height else per_hour)["ts"].max()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--refresh-stations", action="store_true")
    ap.add_argument("--out", default=str(DATA / "air.json"))
    ap.add_argument("--store", default=str(STORE), help="the citizen sensors' recent hours, kept between runs")
    ap.add_argument("--source", choices=["auto", "citizen"], default="auto", help="citizen: use the backup even if the official data is fine")
    args = ap.parse_args()
    if args.refresh_stations:
        refresh_stations()

    rows = json.loads(STATIONS.read_text(encoding="utf-8"))
    home = AREAS[0]   # Bucharest: the only area, and the citizen sensors are only fetched for it

    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start, end = now - timedelta(hours=SCALE_H + 6), now + timedelta(hours=1)
    plain = lambda t: t.astimezone(timezone.utc).replace(tzinfo=None)  # noqa: E731  (times are plain UTC from here on)

    # the citizen sensors: recorded every hour, so the backup has a history when it's needed
    store_path = Path(args.store)
    store = sensor_community.load(store_path)
    try:
        print(f"  sensor.community: {sensor_community.record_live(store, home['lat'], home['lon'], home['radius_km'])} outdoor PM2.5 sensors now", flush=True)
    except Exception as e:  # the official data doesn't need them
        print(f"Sensor.Community live data failed: {e}", file=sys.stderr)

    # official readings: RNMCA's own API first; the EEA copy only if RNMCA is late or fails (it fills the gaps,
    # RNMCA wins where both have an hour)
    fresh = lambda t: t is not None and plain(now) - (t + timedelta(hours=1)) <= timedelta(hours=OFFICIAL_MAX_AGE_H)  # noqa: E731
    parts, rn_info = [], None
    try:
        rn, rn_info = rnmca.fetch(rows, start, end)
        how = (f"{rn_info['interval']} asked, {rn_info['bytes'] // 1024} KB" if rn_info["interval"]
               else "no request: the last one was under 45 min ago")
        print(f"  rnmca: {rn.height} readings ({how}), states {rn_info['states']}", flush=True)
        if not rn.is_empty():
            parts.append(rn.with_columns(pl.lit("rnmca").alias("via")))
    except Exception as e:  # the EEA copy, or the citizen sensors, may still work
        print(f"RNMCA failed: {e}", file=sys.stderr)
    if not parts or not fresh(newest_hour(parts[0], len(rows))):
        try:
            ee = eea.fetch({r["code"] for r in rows}, ["pm25", "pm10"], start, end)
            if not ee.is_empty():
                parts.append(ee.with_columns(pl.lit("eea").alias("via")))
        except Exception as e:  # the backup may still work
            print(f"EEA download failed: {e}", file=sys.stderr)
    meas = pl.concat(parts, how="vertical_relaxed").unique(["station_id", "pollutant", "ts"], keep="first", maintain_order=True) if parts else pl.DataFrame()
    official_last = None
    if not meas.is_empty():
        meas, dropped = clean(meas, {f"eea:{r['code']}": r["area"] for r in rows})
        official_last = newest_hour(meas, len(rows))
    official_ok = fresh(official_last)

    # the citizen sensors' last week (complete days from the archive), cleaned like the stations;
    # with official data alongside, it also keeps their correction factor up to date
    print(f"  sensor.community: {sensor_community.backfill(store, now)} archive files read", flush=True)
    sc = sensor_community.readings(store, plain(start), plain(end))
    if not sc.is_empty():
        sc, sc_dropped = clean(sc, {sid: home["name"] for sid in sc["station_id"].unique().to_list()})
        if official_last is not None:
            print(f"  sensor.community: {sensor_community.learn(store, meas, sc)} hours with official data alongside", flush=True)
    factor, factor_basis = sensor_community.factor(store)
    factor_via = factor_basis["via"] if factor_basis else ["eea"]   # whose station data the correction comes from; the starting value: the EEA copy
    basis_text = "the starting value" if factor_basis is None else f"from {factor_basis['hours']} hours with both"
    print(f"  sensor.community: correction factor {factor} ({basis_text})", flush=True)

    source = "official"
    if (not official_ok or args.source == "citizen") and not sc.is_empty():
        print(f"  official data {'missing' if official_last is None else f'up to {official_last:%Y-%m-%d %H}:00 UTC'}: trying the citizen sensors", flush=True)
        sc_med = sensor_community.median(sc, factor)
        if sc_med.height and (official_last is None or sc_med["ts"].max() > official_last or args.source == "citizen"):
            source, dropped = "citizen", sc_dropped
    sensor_community.save(store, store_path, now)
    if source == "official" and official_last is None:
        raise SystemExit("No readings from the EEA or from Sensor.Community: keeping the previous page live")

    if source == "official":
        sid_of = lambda r: f"eea:{r['code']}"  # noqa: E731
        last = official_last
    else:   # one city-wide "station": the corrected median of the citizen sensors (never a sensor's own place)
        rows = [dict(code="sensor.community", name="Sensor.Community", place=None, type="citizen", lat=home["lat"], lon=home["lon"], area=home["name"])]
        sid_of = lambda r: "sc:median"  # noqa: E731
        meas = sc_med.select(pl.lit("sc:median").alias("station_id"), pl.lit("pm25").alias("pollutant"), "ts", "value")
        last = sc_med["ts"].max()
    axis = [last - timedelta(hours=PAST_H - 1 - i) for i in range(PAST_H)]  # readings: 48 h up to `last`
    # which official channel the values on the page came from: the page credits each one as its terms ask
    via = sorted(meas.filter(pl.col("ts") >= axis[0])["via"].unique().to_list()) if source == "official" and "via" in meas.columns else []
    faxis = [last - timedelta(hours=PAST_H - 1 - i) for i in range(PAST_H + AHEAD_H)]  # forecast: same start, 48 h further

    out_stations = []
    for r in rows:
        sid = sid_of(r)
        entry = dict(code=r["code"], name=r["name"], place=r.get("place"), type=r.get("type"), lat=r["lat"], lon=r["lon"], area=r["area"])
        for p in ("pm25", "pm10"):
            vals = series(meas.filter((pl.col("station_id") == sid) & (pl.col("pollutant") == p)), axis)
            if any(v is not None for v in vals):
                entry[p] = vals
        if "pm25" in entry or "pm10" in entry:
            out_stations.append(entry)

    areas = []
    for a in AREAS:
        here = {sid_of(r) for r in rows if r["area"] == a["name"]}
        has = {p for p in ("pm25", "pm10") if any(s.get(p) for s in out_stations if s["area"] == a["name"])}
        main_p = "pm25" if "pm25" in has else "pm10"  # PM10 only if no PM2.5 station reports
        area = dict(name=a["name"], label=LABELS.get(a["name"], a["name"].capitalize()), lat=a["lat"], lon=a["lon"],
                    radius_km=a["radius_km"], pollutant=main_p, forecast=None, bias=None)
        try:
            f = silam(a["lat"], a["lon"], last - timedelta(hours=SCALE_H), faxis[-1])
            area["forecast"] = {p: series(f[p], faxis) for p in f}
            area["bias"] = {}
            for p in f:
                m = meas.filter(pl.col("station_id").is_in(list(here)) & (pl.col("pollutant") == p))
                med = dict(m.group_by("ts").agg(pl.col("value").median()).iter_rows())
                area["bias"][p] = bias(med, f[p])
        except Exception as e:  # the page still shows the readings without a forecast
            print(f"SILAM forecast failed for {a['name']}: {e}", file=sys.stderr)
        areas.append(area)

    iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731  (t is UTC)
    # air.json is public: it carries the credits too (RNMCA's terms, V.1: tell every user, visibly)
    citizen, fc_ro, fc_en = source == "citizen", "după stații", "to the stations"
    if citizen:
        fc_ro, fc_en = "după senzori", "to the sensors"
    credit = {
        "ro": (["Sursa datelor: RNMCA (Rețeaua Națională de Monitorizare a Calității Aerului, calitateaer.ro). Datele au fost "
                 "obținute gratuit prin API-ul RNMCA și au caracter informativ, neoficial."] if "rnmca" in via else [])
              + (["Unele ore: Agenția Europeană de Mediu (CC BY 4.0), valori provizorii."] if "eea" in via else [])
              + (["Senzorii cetățenilor Sensor.Community (ODC DbCL 1.0): mediana, corectată după stațiile de monitorizare."] if citizen else [])
              + (["Pentru corecție, sursa datelor este RNMCA (calitateaer.ro), date obținute gratuit prin API-ul RNMCA, cu caracter "
                  "informativ, neoficial."] if citizen and "rnmca" in factor_via else [])
              + (["Date pentru corecție: ANPM, prin Agenția Europeană de Mediu (CC BY 4.0), valori provizorii."] if citizen and "eea" in factor_via else [])
              + ["Prognoză: Institutul Meteorologic Finlandez, modelul SILAM (CC BY 4.0), ajustată " + fc_ro + ". Ore în UTC; "
                 "fiecare valoare e media orei care începe la ora indicată. Valori rotunjite la 0,1."],
        "en": (["Data source: RNMCA (Romania's National Air Quality Monitoring Network, calitateaer.ro). The data was "
                 "obtained free of charge through the RNMCA API and is informative, not official."] if "rnmca" in via else [])
              + (["Some hours: European Environment Agency (CC BY 4.0), provisional values."] if "eea" in via else [])
              + (["Sensor.Community citizen sensors (ODC DbCL 1.0): the median, corrected to the monitoring stations."] if citizen else [])
              + (["For the correction, the data source is RNMCA (calitateaer.ro), data obtained free of charge through the RNMCA API, "
                  "informative, not official."] if citizen and "rnmca" in factor_via else [])
              + (["Data for the correction: ANPM, through the European Environment Agency (CC BY 4.0), provisional values."] if citizen and "eea" in factor_via else [])
              + ["Forecast: Finnish Meteorological Institute, SILAM model (CC BY 4.0), adjusted " + fc_en + ". Times in UTC; "
                 "each value is the mean of the hour starting at the time given. Values rounded to 0.1."],
    }
    doc = dict(
        credit={k: " ".join(v) for k, v in credit.items()},
        generated=iso(datetime.now(timezone.utc)),
        latest=iso(last),
        start=iso(axis[0]),  # start (UTC) of the hour of the first value in every series; one value per hour
        source=source,       # "official", or "citizen" while the official data is late
        official_latest=iso(official_last) if official_last else None,   # start of the newest official hour (null: none in a week)
        official_via=via,    # the official values shown came from: "rnmca" (its API), "eea" (the EEA copy); [] = citizen
        # the share of RNMCA's values in the last week already validated by the county agency (the rest are raw), or null
        official_validated_share=round(rn_info["validated_share"], 3) if rn_info and rn_info["validated_share"] is not None and "rnmca" in via else None,
        citizen=dict(sensors=int(sc_med.filter(pl.col("ts") == last)["n"][0]), factor=factor) if source == "citizen" else None,
        # the citizen sensors' correction now; basis null = the starting value (19 Oct - 21 Nov 2026), else
        # {hours, from, to}: the latest hours with both official and citizen data that it was worked out from
        # via: whose station data it comes from ("rnmca", "eea"), for the credit
        citizen_factor=dict(factor=factor, basis=factor_basis, via=factor_via),
        limits=LIMITS,
        bands={p: [[None if math.isinf(hi) else hi, label] for hi, label in EAQI[p]] for p in ("pm25", "pm10")},
        dropped=dropped,
        areas=areas,
        stations=out_stations,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    n_now = sum(1 for s in out_stations for p in ("pm25", "pm10") if s.get(p) and s[p][-1] is not None)
    print(f"wrote {out}: {source} data {via}, latest hour {iso(last)}, {len(out_stations)} stations ({n_now} readings that hour), "
          f"forecast for {sum(a['forecast'] is not None for a in areas)}/{len(areas)} areas, "
          f"bias {[a['bias'] for a in areas]}, dropped {dropped}, {out.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
