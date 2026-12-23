"""Official readings straight from Romania's national air-quality monitoring network (RNMCA), through its API.

The API belongs to the Ministry of Environment, Waters and Forests (MMAP), which runs calitateaer.ro. Access is
free on request, for a personal account, under the "Termeni și condiții de utilizare RNMCA API". Those terms
require every page that shows the data to say that the source is RNMCA, that the data was obtained free through
the API and is informative and unofficial, to give the exact measurement time, to describe any processing and
the scale, and not to mislead (section V). The login is personal and must never be shared (III.2): it lives only
in the GitHub secrets RNMCA_USER / RNMCA_PASSWORD, or is typed at the prompt below. Never write it to a file.

Module used: the "Simplified Data API" (the last days of hourly values, one call per network).
Spec: https://calitateaer.ro:8443/api-docs/Simplified%20Data%20API

From the API's own notes (Swagger UI, "General Service Info"):
  * one network per county, named after its environment agency. RO-APM_B (Bucharest) also holds the Ilfov
    stations: there is no Ilfov network (configuration of 23 Dec 2026). All PM values there are hourly;
  * timestamps are UTC and mark the END of the averaging interval: 12:00Z = the hour (11:00Z, 12:00Z].
    This project stores the hour's start, so ts = dateTime - 1 h (as eea.py does);
  * qaqcState raw -> validated (by the county agency, usually the next working day) -> certified (by ANPM);
    qaqcStatus good / bad / uncertain. Validated values replace the raw ones in place;
  * rate limits per 10 s / minute / hour / day, per account and per module; HTTP 503 = too many requests at
    once, try again in a few seconds; null fields are left out of the answers.
From the Simplified Data API page:
  * cache intervals (availableIntervals, seen 23 Dec 2026): 3h, 12h, 24h, 3d and 7d ("previous 3/7 days plus the
    current day"). The shortest gives only raw values and loses hours when a station's link drops;
  * config/all: the page says to send lastReceivedVersion empty the first time, but the server answers 400 to
    that; -1 works. Then send the version you hold: the config only comes back (newDataAvailable) when it
    changed. Refresh it at regular intervals;
  * data changes about once an hour: don't ask more often (MIN_GAP below). Never ask for the root network (that's the whole
    country); errors come back as ErrorStatus {timestamp, status, error, message, path};
  * 429 = rate limit, wait the seconds in Retry-After; 503 = busy or data not ready, try again later.

    python rnmca.py --probe      # one-off look at the account: asks for the login, saves nothing secret
"""

from __future__ import annotations

import argparse
import getpass
import json
import math
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import requests

API = "https://calitateaer.ro:8443"
HERE = Path(__file__).resolve().parent


def session(prompt: bool = False) -> requests.Session:
    """A session with the account's login: from RNMCA_USER / RNMCA_PASSWORD, or typed in (hidden) if prompt."""
    user, pw = os.environ.get("RNMCA_USER", "").strip(), os.environ.get("RNMCA_PASSWORD", "")
    if (not user or not pw) and prompt:
        user = input("RNMCA user name: ").strip()
        pw = getpass.getpass("RNMCA password (hidden as you type): ")
    if not user or not pw:
        raise RuntimeError("no RNMCA login (RNMCA_USER / RNMCA_PASSWORD)")
    s = requests.Session()
    s.auth = (user, pw)   # basic authentication (RFC 7617), as the API asks
    s.headers.update({"Accept": "application/json", "Accept-Encoding": "gzip"})   # the API asks for gzip
    return s


def _get(s: requests.Session, path: str, **params) -> tuple[requests.Response, object]:
    # HTTP 503 = busy, or the data isn't ready yet (the API: try again in a few seconds): up to 3 more tries, 5, 10
    # and 20 s later. A 429 (rate limit) is not retried: its Retry-After can be long, and the job has other sources.
    for wait in (5, 10, 20, None):
        r = s.get(API + path, params=params, timeout=120)
        if r.status_code != 503 or wait is None:
            break
        time.sleep(wait)
    try:
        body = r.json()
    except ValueError:
        body = r.text[:500]
    return r, body


def _km(lat1, lon1, lat2, lon2) -> float:
    p = math.pi / 180
    a = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def _walk(nets: list, depth: int = 0, path: tuple = ()):
    for n in nets or []:
        yield n, depth, path + (n.get("code") or n.get("name") or str(n.get("id")),)
        yield from _walk(n.get("subNetworks"), depth + 1, path + (n.get("code") or n.get("name") or str(n.get("id")),))


# ---------------------------------------------------------------- for air_job.py


STORE = HERE / "cache" / "rnmca.json"   # the last week's values; the workflow carries it from run to run
NETWORK = "RO-APM_B"   # Bucharest's network; the Ilfov stations are in it too (configuration of 23 Dec 2026)
SHORT, LONG = "24h", "7d"   # every hour the last day; instead, the whole week once a day (validated values, gaps)
LONG_EVERY_H = 24   # the network validates once a working day, so once a day is enough ("only what you need")
CONFIG_EVERY_H = 24   # the API asks to refresh the configuration regularly; unchanged, the answer is tiny
# at most one data request per hour, as declared to MMAP: GitHub's timer, the Netlify hourly kick and a push can
# all start the job in the same hour, and a run that comes under 45 min after the last request uses the values held
MIN_GAP = timedelta(minutes=45)
KEEP_H = 8 * 24
PARAMS = {"PM2.5": "pm25", "PM10": "pm10"}
# qaqcState comes in the account's language (Romanian here): raw -> validated by the county agency -> certified by ANPM
STATES = {"bruta": "raw", "raw": "raw", "validata": "validated", "validated": "validated",
          "certificata": "certified", "certified": "certified"}


def _state(s) -> str:
    """raw / validated / certified, whatever the account language ("Validata", "Validată", "validated")."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", str(s)) if not unicodedata.combining(c)).lower().strip()
    return STATES.get(plain, plain)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(path: Path = STORE) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _config(s: requests.Session, store: dict, now: datetime) -> None:
    """The Bucharest network's id, from the configuration. Asked again once a day, with the version held, so the
    full configuration only comes back when it changed."""
    checked = _when(store.get("config_at"))
    if store.get("network") and checked and now - checked < timedelta(hours=CONFIG_EVERY_H):
        return
    # the API page says "empty" for no configuration yet, but the server answers 400 to that (23 Dec 2026): -1 works
    held = store.get("config_version")
    held = held if store.get("network") and held is not None else -1   # no network id: ask for all of it
    r, body = _get(s, "/airquality/simplified/config/all", lastReceivedVersion=held)
    if r.status_code != 200 or not isinstance(body, dict):
        raise RuntimeError(f"configuration: HTTP {r.status_code} {str(body)[:200]}")
    if body.get("newDataAvailable") and body.get("userConfiguration"):
        conf = body["userConfiguration"]
        net = next((n for n, _, _ in _walk(conf.get("networks")) if n.get("code") == NETWORK), None)
        if net is None:
            raise RuntimeError(f"configuration: no network {NETWORK}")
        store.update(config_version=conf.get("version"), network=net["id"],
                     locations=sorted(l.get("code") for l in net.get("locations") or [] if l.get("code")))
    store["config_at"] = _iso(now)


def fetch(rows: list[dict], start: datetime, end: datetime, store_path: Path = STORE,
          s: requests.Session | None = None) -> tuple[pl.DataFrame, dict]:
    """Hourly PM2.5 and PM10 of the stations in `rows` (stations.json, matched by their "rnmca" code) in [start, end).

    Returns the readings, station_id "eea:<code>" (the station list's key, the same as eea.fetch's, so the two
    sources line up), pollutant, ts (plain UTC, the START of the hour), value; and a summary for air.json.
    Only values the network marks valid. A value later marked invalid is dropped; a validated one replaces the raw.
    At most one data request per MIN_GAP: a second run in the same hour uses the values held.
    """
    now = datetime.now(timezone.utc)
    store = load(store_path)
    vals = store.setdefault("values", {})   # "B-1|pm25|<end of the hour>" -> [value, state]
    asked = _when(store.get("asked_at"))
    code, size = None, 0   # None: no request this run
    if not (vals and asked and timedelta(0) <= now - asked < MIN_GAP):
        s = s or session(prompt=sys.stdin.isatty() and not os.environ.get("CI"))
        try:
            _config(s, store, now)
        except (requests.RequestException, RuntimeError) as e:
            if not store.get("network"):
                raise
            print(f"  rnmca: configuration check failed, keeping network {store['network']} (retried next run): {e}",
                  file=sys.stderr)
        if not store.get("network"):
            raise RuntimeError(f"configuration: no network {NETWORK} received")
        newest = max((t for t in (_when(k.rsplit("|", 1)[1]) for k in vals) if t), default=None)
        full_at = _when(store.get("full_at"))
        whole = (newest is None or now - newest > timedelta(hours=20)
                 or full_at is None or now - full_at >= timedelta(hours=LONG_EVERY_H))
        code = LONG if whole else SHORT
        r, body = _get(s, "/airquality/simplified/data/recent/network", networkId=store["network"], intervalCode=code)
        store["asked_at"] = _iso(now)   # counts even when it failed: the next try waits for the next hour
        size = len(r.content)
        if r.status_code != 200 or not isinstance(body, dict) or "locationsData" not in body:
            _save(store_path, store)
            raise RuntimeError(f"data: HTTP {r.status_code} {str(body)[:200]}")
        if body.get("error"):
            print(f"  rnmca: the answer reports an error: {body['error']!r}", file=sys.stderr)
        for loc in body["locationsData"]:
            for t in loc.get("locationDataForTimestamps") or []:
                for mv in t.get("measurementValuesData") or []:
                    p = PARAMS.get((mv.get("parameter") or "").replace(" ", "").upper())
                    if p is None or not t.get("dateTime"):
                        continue
                    key = f"{loc.get('locationCode')}|{p}|{t['dateTime']}"
                    v = mv.get("usedValue")
                    if mv.get("valid") is True and isinstance(v, (int, float)):
                        vals[key] = [round(float(v), 3), _state(mv.get("qaqcState"))]
                    else:
                        vals.pop(key, None)   # invalid (or marked invalid since): not shown
        if whole:
            store["full_at"] = _iso(now)
    cutoff = now - timedelta(hours=KEEP_H)
    store["values"] = {k: v for k, v in vals.items() if (_when(k.rsplit("|", 1)[1]) or now) >= cutoff}
    _save(store_path, store)

    code_of = {r["rnmca"]: r["code"] for r in rows if r.get("rnmca")}
    plain = lambda t: t.astimezone(timezone.utc).replace(tzinfo=None)  # noqa: E731
    a, b = plain(start) if start.tzinfo else start, plain(end) if end.tzinfo else end
    out, states = [], {}
    for k, (v, state) in store["values"].items():
        loc, p, stamp = k.split("|")
        ts = plain(_when(stamp)) - timedelta(hours=1)   # the API stamps the END of the hour
        if loc in code_of and a <= ts < b:
            out.append((f"eea:{code_of[loc]}", p, ts, v))
            states[state] = states.get(state, 0) + 1
    # the share already validated (or certified). Not "validated up to <date>": one station can stay raw for days
    # (B-20 had a raw hour from 15 Dec on 23 Dec), so no single date is true for all
    total = sum(states.values())
    validated = (states.get("validated", 0) + states.get("certified", 0)) / total if total else None
    df = pl.DataFrame(out, schema={"station_id": pl.Utf8, "pollutant": pl.Utf8, "ts": pl.Datetime("us"), "value": pl.Float64},
                      orient="row")
    info = dict(interval=code, bytes=size, states=states, validated_share=validated)
    return df, info


def _save(path: Path, store: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, separators=(",", ":")), encoding="utf-8")


# ---------------------------------------------------------------- the one-off probe


_UNITS = (("min", 1 / 60), ("săpt", 168), ("sapt", 168), ("week", 168), ("zi", 24), ("day", 24), ("d", 24),
          ("or", 1), ("hour", 1), ("h", 1))


def _intervals(body) -> list[tuple[str, str, float | None]]:
    """The cache intervals as (code, name, hours), shortest first. Hours are read from the name or code
    ('24h', 'Ultimele 7 zile'); ones that can't be read go last, in code order."""
    if isinstance(body, dict):
        pairs = [(str(k), str(v)) for k, v in body.items()]
    elif isinstance(body, list):
        pairs = [(str(e.get("code", e)), str(e.get("name", ""))) if isinstance(e, dict) else (str(e), "") for e in body]
    else:
        return []
    out = []
    for code, name in pairs:
        hours = None
        for text in (name, code):
            m = re.search(r"(\d+(?:[.,]\d+)?)\s*([a-zăîâșțş]+)", text.lower())
            unit = m and next((h for u, h in _UNITS if m.group(2).startswith(u)), None)
            if unit:
                hours = float(m.group(1).replace(",", ".")) * unit
                break
        out.append((code, name, hours))
    return sorted(out, key=lambda x: (x[2] is None, x[2] or 0, x[0]))


def _when(stamp: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None


def _summary(nid, code, data) -> None:
    """What one network or location answer holds: locations, hours, raw vs validated PM values, the newest hour."""
    if not isinstance(data, dict) or "locationsData" not in data:
        print(f"    {nid} / {code}: not data: {str(data)[:300]}")
        return
    ld = data.get("locationsData") or []
    errs = [(l.get("locationCode"), l.get("error")) for l in ld if l.get("error")]
    stamps = sorted({t.get("dateTime") for l in ld for t in l.get("locationDataForTimestamps") or []} - {None})
    states, newest, sample = {}, {}, None
    for l in ld:
        for t in l.get("locationDataForTimestamps") or []:
            for mv in t.get("measurementValuesData") or []:
                if (mv.get("parameter") or "").upper().replace(" ", "") not in ("PM2.5", "PM10"):
                    continue
                k = (mv.get("parameter"), mv.get("valid"), mv.get("qaqcState"), mv.get("qaqcStatus"))
                states[k] = states.get(k, 0) + 1
                newest[k[2]] = max(newest.get(k[2], ""), t.get("dateTime") or "")
                if sample is None and "2" in (mv.get("parameter") or ""):
                    sample = dict(location=l.get("locationCode"), dateTime=t.get("dateTime"), **mv)
    print(f"    {nid} / {code}: info={data.get('info')!r} error={data.get('error')!r} {len(ld)} locations, "
          f"{len(stamps)} timestamps, first {stamps[:1]}, last {stamps[-1:]}" + (f", location errors {errs[:5]}" if errs else ""))
    for k, v in sorted(states.items(), key=lambda kv: -kv[1])[:12]:
        print(f"      PM rows (parameter, valid, state, status) {k}: {v}")
    now = datetime.now(timezone.utc)
    for state, stamp in sorted(newest.items(), key=lambda kv: str(kv[0])):
        end = _when(stamp)
        if end:   # the API's stamp ends the hour; this project keys an hour by its start
            print(f"      newest {state}: {stamp} = hour from {end - timedelta(hours=1):%H:%M} to {end:%H:%M} UTC, "
                  f"{(now - end).total_seconds() / 3600:.1f} h ago")
    if sample:
        print(f"      one PM2.5 row as sent: {json.dumps(sample, ensure_ascii=False)[:400]}")


def probe(out: Path) -> None:
    """What the account can see, saved to `out` (no login in it): intervals, the network tree, Bucharest and
    Ilfov locations matched to the page's station list, and one sample of their recent data."""
    out.mkdir(parents=True, exist_ok=True)
    s = session(prompt=True)
    limits = {}

    def note(r: requests.Response, what: str) -> None:
        hdr = {k: v for k, v in r.headers.items() if "limit" in k.lower() or "retry" in k.lower()}
        limits[what] = dict(status=r.status_code, headers=hdr, kb=round(len(r.content) / 1024, 1),
                            seconds=round(r.elapsed.total_seconds(), 1))
        print(f"  {what}: HTTP {r.status_code}, {len(r.content) / 1024:.0f} KB unpacked, {r.elapsed.total_seconds():.1f} s"
              + (f"  {hdr}" if hdr else ""), flush=True)
        if r.status_code == 429:
            raise SystemExit(f"Rate limit reached: the API asks to wait {r.headers.get('Retry-After', '?')} s. Try again later.")

    # the API's order: 1. the configuration, 2. the cache intervals, 3. the data
    r, cfg = _get(s, "/airquality/simplified/config/all", lastReceivedVersion=-1)   # -1 = "I have none yet"
    note(r, "config/all")
    if r.status_code in (401, 403):
        raise SystemExit("The login was refused (HTTP %d). Check the user name and password." % r.status_code)
    (out / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    conf = (cfg or {}).get("userConfiguration") or {}
    print(f"  config version {conf.get('version')}, language {conf.get('language')}, newDataAvailable {(cfg or {}).get('newDataAvailable')}")

    r, intervals = _get(s, "/airquality/simplified/data/recent/availableIntervals")
    note(r, "availableIntervals")
    (out / "intervals.json").write_text(json.dumps(intervals, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  intervals: {intervals}")

    stations = json.loads((HERE / "data" / "stations.json").read_text(encoding="utf-8"))
    tree, picked, locs, country = [], [], [], set()
    for n, depth, path in _walk(conf.get("networks")):
        if depth == 0 and n.get("subNetworks"):
            country.add(n.get("id"))   # a root over the county networks: never asked for whole (the API's request)
        tree.append(f"{'  ' * depth}{n.get('id')} {n.get('code')} | {n.get('name')} | {len(n.get('locations') or [])} locations")
        for loc in n.get("locations") or []:
            lat, lon = loc.get("latitude"), loc.get("longitude")
            if lat is None or lon is None or _km(lat, lon, 44.4268, 26.1025) > 40:
                continue
            near = min(stations, key=lambda st: _km(lat, lon, st["lat"], st["lon"]))
            params = sorted({mv.get("parameter") for mv in loc.get("measurementValues") or []} - {None})
            locs.append(dict(network=n.get("id"), path="/".join(path), id=loc.get("id"), code=loc.get("code"), name=loc.get("name"),
                             lat=lat, lon=lon, end=loc.get("endDate"), source=loc.get("emissionSourceType"), area=loc.get("areaType"),
                             params=params, eea_near=near["code"], eea_km=round(_km(lat, lon, near["lat"], near["lon"]), 3),
                             pm_values=[dict(id=mv.get("id"), param=mv.get("parameter"), name=mv.get("name"), type=mv.get("measurementValueType"),
                                             subtype=mv.get("measurementValueSubtype"), unit=mv.get("measurementUnit"))
                                        for mv in loc.get("measurementValues") or [] if (mv.get("parameter") or "").upper().replace(" ", "") in ("PM2.5", "PM10")]))
            if n.get("id") not in picked:
                picked.append(n.get("id"))
    (out / "networks.txt").write_text("\n".join(tree), encoding="utf-8")
    (out / "locations_near_bucharest.json").write_text(json.dumps(locs, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  {len(tree)} networks; {len(locs)} locations within 40 km of Bucharest, in networks {picked}")
    for l in locs:
        print(f"    {l['code']:>8} {str(l['name'])[:28]:28} {','.join(l['params'])[:60]:60} ~{l['eea_near']} {l['eea_km']} km")

    # Recent data. The API: the shortest interval gives only raw values and can miss hours when a station's
    # transmission fails; a longer one also brings the values validated since. So: the Bucharest network with the
    # shortest and the longest interval (to compare), the other nearby networks with the longest only.
    ivs = _intervals(intervals)
    short, long_ = (ivs[0][0], ivs[-1][0]) if ivs else (None, None)
    print(f"  intervals by length: {[(c, n, h) for c, n, h in ivs]}; shortest {short!r}, longest {long_!r}")
    near = {nid: sum(1 for l in locs if l["network"] == nid and _km(l["lat"], l["lon"], 44.4268, 26.1025) < 15) for nid in picked}
    main = max(picked, key=lambda nid: near[nid]) if picked else None
    calls = [("network", main, short)] if short != long_ else []
    calls += [("network", nid, long_) for nid in picked]
    if any(nid in country for _, nid, _ in calls):   # locations hang straight off the root: ask for them one by one
        calls = [c for c in calls if c[1] not in country]
        calls += [("location", l["id"], long_) for l in locs if l["network"] in country][:10]
    for kind, nid, code in calls:
        r, data = _get(s, f"/airquality/simplified/data/recent/{kind}", **{f"{kind}Id": nid, "intervalCode": code})
        note(r, f"data {kind} {nid} interval {code}")
        (out / f"data_{kind}_{nid}_{code}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        _summary(f"{kind} {nid}", code, data)
    (out / "limits.json").write_text(json.dumps(limits, indent=1), encoding="utf-8")
    print(f"\nRun at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Saved to {out} (no login in it). Tell Claude it's done.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--probe", action="store_true", help="look at the account and save what it sees (asks for the login)")
    ap.add_argument("--out", default=str(HERE / "cache" / "rnmca-probe"))
    a = ap.parse_args()
    if not a.probe:
        ap.print_help()
        sys.exit(0)
    probe(Path(a.out))
