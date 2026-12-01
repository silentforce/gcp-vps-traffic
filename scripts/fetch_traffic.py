#!/usr/bin/env python3
"""Fetch official monthly egress metrics & VM states from GCP APIs.

Uses only Python standard library. Authenticates via a short-lived OAuth2
access token passed in GCP_ACCESS_TOKEN (obtained from GitHub OIDC Workload
Identity Federation or `gcloud auth print-access-token`).

Outputs aggregated GiB usage per region (Taiwan / Hong Kong / Singapore) and
VM running status into data/traffic.json without storing any IP addresses,
project IDs, hostnames, or credentials.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "traffic.json"
CST = timezone(timedelta(hours=8))
GIB = 1024 ** 3

REGION_META = {
    "asia-east1": {"key": "taiwan", "label": "台湾"},
    "asia-east2": {"key": "hongkong", "label": "香港"},
    "asia-southeast1": {"key": "singapore", "label": "新加坡"},
}


def api_get(url: str, token: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"HTTP {exc.code} for {url}\n{body}", file=sys.stderr)
        sys.exit(1)


def zone_to_region(zone: str) -> str:
    # e.g. "asia-east1-b" or ".../zones/asia-east1-b" -> "asia-east1"
    name = zone.rsplit("/", 1)[-1]
    parts = name.split("-")
    if len(parts) >= 2:
        return "-".join(parts[:2])
    return ""


def fetch_monthly_egress_bytes(project: str, token: str, now_utc: datetime) -> dict:
    start_utc = now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    fmt = lambda dt: dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    params = {
        "filter": 'metric.type="compute.googleapis.com/instance/network/sent_bytes_count"',
        "interval.startTime": fmt(start_utc),
        "interval.endTime": fmt(now_utc),
        "aggregation.alignmentPeriod": "3600s",
        "aggregation.perSeriesAligner": "ALIGN_SUM",
        "pageSize": 500,
    }
    base_url = (
        "https://monitoring.googleapis.com/v3/projects/"
        + urllib.parse.quote(project, safe="")
        + "/timeSeries"
    )

    totals = {"taiwan": 0, "hongkong": 0, "singapore": 0}
    page_token = None
    while True:
        q = dict(params)
        if page_token:
            q["pageToken"] = page_token
        data = api_get(base_url + "?" + urllib.parse.urlencode(q), token)
        for series in data.get("timeSeries", []):
            zone = series.get("resource", {}).get("labels", {}).get("zone", "")
            region = zone_to_region(zone)
            meta = REGION_META.get(region)
            if not meta:
                continue
            key = meta["key"]
            for pt in series.get("points", []):
                val = pt.get("value", {})
                raw = val.get("int64Value")
                if raw is not None:
                    totals[key] += int(raw)
                elif val.get("doubleValue") is not None:
                    totals[key] += int(round(float(val["doubleValue"])))
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return totals


def fetch_vm_statuses(project: str, token: str) -> dict:
    url = (
        "https://compute.googleapis.com/compute/v1/projects/"
        + urllib.parse.quote(project, safe="")
        + "/aggregated/instances?fields=items/*/instances(zone,status)"
    )
    data = api_get(url, token)
    statuses = {"taiwan": "UNKNOWN", "hongkong": "UNKNOWN", "singapore": "UNKNOWN"}
    for zone_scope, payload in data.get("items", {}).items():
        for inst in payload.get("instances", []):
            region = zone_to_region(inst.get("zone", zone_scope))
            meta = REGION_META.get(region)
            if not meta:
                continue
            key = meta["key"]
            st = inst.get("status", "UNKNOWN")
            # If any instance in the region is RUNNING, mark region RUNNING
            if statuses[key] != "RUNNING":
                statuses[key] = st
    return statuses


def load_existing() -> dict:
    if DATA_PATH.exists():
        return json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return {
        "freeTierGiB": 200,
        "totalFreeTierGiB": 600,
        "currentMonth": "",
        "updatedAt": "",
        "nodes": {},
        "months": {},
    }


def main() -> None:
    token = os.environ.get("GCP_ACCESS_TOKEN", "").strip()
    project = os.environ.get("GCP_PROJECT_ID", "").strip()
    force = os.environ.get("FORCE_SNAPSHOT", "0") == "1"

    if not token or not project:
        print("GCP_ACCESS_TOKEN and GCP_PROJECT_ID must be set", file=sys.stderr)
        sys.exit(1)

    now_utc = datetime.now(timezone.utc)
    now_cst = now_utc.astimezone(CST)

    totals_bytes = fetch_monthly_egress_bytes(project, token, now_utc)
    statuses = fetch_vm_statuses(project, token)

    values_gib = {k: round(v / GIB, 4) for k, v in totals_bytes.items()}
    month_key = now_utc.strftime("%Y-%m")
    today_str = now_cst.strftime("%Y-%m-%d")
    time_str = now_cst.strftime("%H:%M")

    doc = load_existing()
    doc["freeTierGiB"] = 200
    doc["totalFreeTierGiB"] = 600
    doc["currentMonth"] = month_key

    prev_nodes = doc.get("nodes", {})
    new_nodes = {}
    for region, meta in REGION_META.items():
        k = meta["key"]
        new_nodes[k] = {
            "label": meta["label"],
            "region": region,
            "status": statuses.get(k, "UNKNOWN"),
        }

    months = doc.setdefault("months", {})
    month_obj = months.setdefault(month_key, {"snapshots": []})
    snaps = month_obj.setdefault("snapshots", [])

    new_snap = {
        "date": today_str,
        "time": time_str,
        "taiwan": values_gib["taiwan"],
        "hongkong": values_gib["hongkong"],
        "singapore": values_gib["singapore"],
    }

    last_snap = snaps[-1] if snaps else None
    traffic_changed = (
        last_snap is None
        or last_snap.get("date") != today_str
        or round(float(last_snap.get("taiwan", 0)), 3) != round(values_gib["taiwan"], 3)
        or round(float(last_snap.get("hongkong", 0)), 3) != round(values_gib["hongkong"], 3)
        or round(float(last_snap.get("singapore", 0)), 3) != round(values_gib["singapore"], 3)
    )
    status_changed = prev_nodes != new_nodes

    if not force and not traffic_changed and not status_changed:
        print(f"No meaningful delta ({values_gib}, statuses={statuses}); skipping write.")
        return

    # Replace snapshot if same date+time, else append
    snaps = [
        s for s in snaps
        if not (s.get("date") == today_str and s.get("time") == time_str)
    ]
    snaps.append(new_snap)
    snaps.sort(key=lambda s: (s.get("date", ""), s.get("time", "")))
    month_obj["snapshots"] = snaps
    doc["nodes"] = new_nodes
    doc["updatedAt"] = now_cst.strftime("%Y-%m-%dT%H:%M:%S+08:00")

    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATA_PATH.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Updated {DATA_PATH}: month={month_key} gib={values_gib} statuses={statuses}")


if __name__ == "__main__":
    main()
