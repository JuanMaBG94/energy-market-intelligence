"""Download and validate original EIA and Census files into dated snapshots."""

import argparse
import csv
import hashlib
import io
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zipfile import BadZipFile, ZipFile

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
EIA = "https://api.eia.gov/v2/electricity/retail-sales/"
CENSUS = "https://www.census.gov/data/datasets/time-series/demo/popest/2020s-state-total.html"
START = "2020-01"
PAGE = 5000
METRICS = ("revenue", "sales", "customers", "price")
API_UNITS = dict(revenue="million dollars", sales="million kilowatt hours",
                 customers="number of customers", price="cents per kilowatt-hour")
MONTH = re.compile(r"\d{4}-(?:0[1-9]|1[0-2])")


def utc_now():
    return datetime.now(timezone.utc)


def valid_unit(metric, unit):
    # EIA uses both "kilowatthour" and "kilowatt-hour" in retail-sales responses.
    canonical = lambda s: s.casefold().strip().replace("kilowatt-", "kilowatt").replace("kilowatt ", "kilowatt")
    return isinstance(unit, str) and canonical(unit) == canonical(API_UNITS[metric])


def fetch(session, url, params=None):
    for attempt in range(1, 5):
        delay = 2 ** (attempt - 1)
        try:
            response = session.get(url, params=params, timeout=(10, 90))
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
            reason = type(exc).__name__
        else:
            if response.status_code == 200:
                return response
            reason = f"HTTP {response.status_code}"
            if response.status_code not in {408, 429, 500, 502, 503, 504}:
                raise ValueError(f"{url} returned {reason}")
            retry_after = response.headers.get("Retry-After", "")
            if retry_after.isdecimal():
                delay = max(delay, int(retry_after))
        if delay > 120:
            raise ValueError(f"{url} returned {reason}. Server requests a wait of {delay}s")
        if attempt == 4:
            raise ValueError(f"Download failed for {url} ({reason})")
        logging.warning("%s from %s. Retrying in %ds", reason, url, delay)
        time.sleep(delay)


def archive(folder, name, content, url, **details):
    (folder / name).write_bytes(content)
    return dict(file=name, source=url, retrieved_utc=utc_now().isoformat(),
                bytes=len(content), sha256=hashlib.sha256(content).hexdigest(), **details)


def eia_response(session, url, params, key):
    response = fetch(session, url, {**params, "api_key": key})
    body = response.json()
    if body.get("error") or not isinstance(body.get("response"), dict):
        raise ValueError("Invalid EIA response envelope")
    raw = response.content
    if key != "DEMO_KEY" and key.encode() in raw:
        # EIA echoes request.params.api_key. Preserve source observation bytes.
        raw = re.sub(rb'("api_key"\s*:\s*")' + re.escape(key.encode()) + rb'"',
                     rb'\g<1>[REDACTED]"', raw)
        if key.encode() in raw:
            raise ValueError("Unexpected credential outside EIA request metadata")
    return raw, body["response"]


def extract_eia(session, folder):
    key = os.getenv("EIA_API_KEY") or "DEMO_KEY"
    metadata_receipt = folder / "metadata.json.receipt"
    if metadata_receipt.exists():
        receipt = json.loads(metadata_receipt.read_bytes())
        raw = (folder / "metadata.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
            raise ValueError("EIA metadata checkpoint differs from its receipt")
        meta = json.loads(raw)["response"]
    else:
        raw, meta = eia_response(session, EIA, {}, key)
        receipt = archive(folder, "metadata.json", raw, EIA)
    end = meta["endPeriod"]
    if not MONTH.fullmatch(end) or end < START:
        raise ValueError("Invalid monthly endPeriod in EIA metadata")
    units = {m: meta["data"][m]["units"] for m in METRICS}
    if not all(valid_unit(m, units[m]) for m in METRICS):
        raise ValueError(f"Unsupported EIA units: {units}")
    if not metadata_receipt.exists():
        pending = metadata_receipt.with_suffix(".tmp")
        pending.write_text(json.dumps(receipt), encoding="utf-8")
        pending.replace(metadata_receipt)
    files = [receipt]
    params = {"frequency": "monthly", "start": START, "end": end,
              "data[]": list(METRICS), "length": PAGE}
    for i, column in enumerate(("period", "stateid", "sectorid")):
        params[f"sort[{i}][column]"] = column
        params[f"sort[{i}][direction]"] = "asc"

    offset = 0
    total = None
    seen = set()
    periods = set()
    while total is None or offset < total:
        query = {**params, "offset": offset}
        name = f"page_{offset:06d}.json"
        checkpoint = folder / f"{name}.receipt"
        if checkpoint.exists():
            receipt = json.loads(checkpoint.read_text(encoding="utf-8"))
            raw = (folder / name).read_bytes()
            if receipt["parameters"] != query or hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
                raise ValueError("EIA checkpoint no longer matches. Start a fresh extraction")
            page = json.loads(raw)["response"]
        else:
            raw, page = eia_response(session, EIA + "data/", query, key)
        count = int(page["total"])
        if count <= 0 or (total is not None and count != total):
            raise ValueError("Empty or changing EIA result set")
        total = count
        rows = page["data"]
        if not isinstance(rows, list) or len(rows) != min(PAGE, total - offset):
            raise ValueError(f"Incomplete EIA page at offset {offset}")
        for row in rows:
            period = row["period"]
            grain = (period, row["stateid"], row["sectorid"])
            if not all(grain) or not MONTH.fullmatch(period) or not START <= period <= end or grain in seen:
                raise ValueError(f"Unexpected or repeated EIA key {grain}")
            if any(m not in row or not valid_unit(m, row.get(m + "-units")) for m in METRICS):
                raise ValueError(f"Unexpected EIA metric or unit at {grain}")
            seen.add(grain)
            periods.add(period)
        if not checkpoint.exists():
            receipt = archive(folder, name, raw, EIA + "data/", parameters=query, rows=len(rows))
            pending = checkpoint.with_suffix(".tmp")
            pending.write_text(json.dumps(receipt), encoding="utf-8")
            pending.replace(checkpoint)
        files.append(receipt)
        offset += len(rows)
        logging.info("EIA %d of %d rows", offset, total)
    end_year, end_month = map(int, end.split("-"))
    if len(periods) != (end_year - 2020) * 12 + end_month:
        raise ValueError("Missing months in EIA snapshot")
    return dict(source="EIA electricity retail sales", start=START, end=end, units=units,
                rows=total, months=len(periods), files=files)


def extract_census(session, folder):
    page = fetch(session, CENSUS)
    links = BeautifulSoup(page.content, "html.parser").select("a[href]")
    candidates = []
    for link in links:
        url = urljoin(page.url, link["href"])
        parsed = urlsplit(url)
        name = parsed.path.rsplit("/", 1)[-1]
        match = re.fullmatch(r"NST-EST(\d{4})-ALLDATA\.csv", name, re.I)
        if (match and int(match[1]) >= 2025 and parsed.scheme == "https"
                and parsed.hostname in {"www.census.gov", "www2.census.gov"}):
            candidates.append((int(match[1]), name, url))
    for year, name, url in sorted(set(candidates), reverse=True):
        response = fetch(session, url)
        reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        years = list(range(2020, year + 1))
        required = {"SUMLEV", "REGION", "DIVISION", "STATE", "NAME", *(f"POPESTIMATE{y}" for y in years)}
        if not required.issubset(reader.fieldnames or []):
            logging.warning("Incompatible Census schema in %s", name)
            continue
        rows = list(reader)
        with (ROOT / "data/reference/state.txt").open(encoding="utf-8-sig") as f:
            expected = {r["STATE"] for r in csv.DictReader(f, delimiter="|")
                        if int(r["STATE"]) < 60 or r["STATE"] == "72"}
        states = [r["STATE"] for r in rows if r["SUMLEV"] == "040"]
        if set(states) != expected or len(states) != len(expected):
            raise ValueError(f"Incomplete state coverage in {name}")
        files = [archive(folder, "catalog.html", page.content, page.url),
                 archive(folder, name, response.content, response.url)]
        logging.info("Census %s, %d rows", name, len(rows))
        return dict(source="U.S. Census Bureau population estimates", vintage=year,
                    years=years, rows=len(rows), files=files)
    raise ValueError("No compatible NST-EST2025-ALLDATA or newer Census CSV found")


def extract_bulk(session, folder):
    url = "https://www.eia.gov/opendata/bulk/ELEC.zip"
    path = folder / "ELEC.zip"
    for attempt in range(3):
        digest = hashlib.sha256()
        try:
            with session.get(url, timeout=(10, 90), stream=True) as response:
                response.raise_for_status()
                with path.open("wb") as output:
                    for chunk in response.iter_content(1024 * 1024):
                        output.write(chunk)
                        digest.update(chunk)
            with ZipFile(path) as archive_file:
                if archive_file.getinfo("ELEC.txt").file_size == 0:
                    raise ValueError("Empty EIA bulk data")
            break
        except requests.HTTPError as exc:
            if exc.response.status_code not in {408, 429, 500, 502, 503, 504} or attempt == 2:
                raise
            delay = exc.response.headers.get("Retry-After", "")
            if delay.isdecimal() and int(delay) > 120:
                raise
            time.sleep(max(2 ** attempt, int(delay) if delay.isdecimal() else 0))
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError, BadZipFile):
            if attempt == 2:
                raise ValueError("Incomplete EIA bulk download")
            time.sleep(2 ** attempt)
    return dict(source=url, retrieved_utc=utc_now().isoformat(),
                last_modified=response.headers.get("Last-Modified"),
                files=[dict(file=path.name, bytes=path.stat().st_size, sha256=digest.hexdigest())])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("all", "eia", "census", "eia_bulk"), default="all")
    parser.add_argument("--resume-eia", metavar="RUN", help="Resume an incomplete EIA run by its UTC ID")
    args = parser.parse_args()
    if args.resume_eia and (args.source not in ("eia", "all") or
                            not re.fullmatch(r"\d{8}T\d{12}Z", args.resume_eia)):
        parser.error("--resume-eia needs a valid EIA run ID")
    load_dotenv(ROOT / ".env")
    run = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(logs / f"{run}.log")])
    failed = False
    with requests.Session() as session:
        for source, extract in (("census", extract_census), ("eia", extract_eia), ("eia_bulk", extract_bulk)):
            if args.source != source and not (args.source == "all" and source != "eia_bulk"):
                continue
            parent = RAW / source
            parent.mkdir(parents=True, exist_ok=True)
            try:
                snapshot_id = (args.resume_eia if source == "eia" else None) or run
                folder = parent / (snapshot_id + ".partial")
                resume = source == "eia" and bool(args.resume_eia)
                if resume and not folder.is_dir():
                    raise ValueError(f"No partial EIA run {snapshot_id}")
                folder.mkdir(exist_ok=resume)
                manifest = extract(session, folder)
                (folder / "manifest.json").write_text(
                    json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                folder.rename(parent / snapshot_id)
                for receipt in (parent / snapshot_id).glob("*.receipt"):
                    receipt.unlink()
                logging.info("Saved %s", parent / snapshot_id)
            except (ValueError, KeyError, TypeError, OSError, csv.Error) as exc:
                # requests exceptions can include the full URL and credentials.
                message = type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc)
                logging.error("%s extraction failed: %s", source, message)
                failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
