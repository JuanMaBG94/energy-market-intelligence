"""Build Phase 2 tables from completed, hash-verified Phase 1 snapshots."""

import argparse
import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pandas as pd

from extract import API_UNITS, RAW, ROOT, START, utc_now, valid_unit


GRAIN = ["period", "geo_code", "sector_code"]
METRICS = ["revenue", "sales", "customers", "price"]
BULK_UNITS = {**API_UNITS, "sales": "million kilowatthours", "price": "cents per kilowatthour"}
SECTORS = {"RES", "COM", "IND", "TRA", "OTH", "ALL"}
REGIONS = {"NEW", "MAT", "ENC", "WNC", "SAT", "ESC", "WSC", "MTN", "PCC", "PCN"}
OUTPUT = ROOT / "data" / "processed"


def latest(source):
    paths = [p for p in (RAW / source).glob("*/manifest.json")
             if not p.parent.name.endswith(".partial")]
    return max(paths, default=None)


def verified_files(manifest):
    info = json.loads(manifest.read_text(encoding="utf-8"))
    paths = []
    for item in info["files"]:
        path = manifest.parent / item["file"]
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if path.stat().st_size != item["bytes"] or digest != item["sha256"]:
            raise ValueError(f"File differs from manifest: {path}")
        paths.append(path)
    return info, paths


def require_unique(df, columns):
    if df[columns].isna().any().any():
        raise ValueError(f"Null key in {columns}")
    duplicates = df.duplicated(columns, keep=False)
    if duplicates.any():
        raise ValueError(f"{duplicates.sum()} duplicate-key rows: {df.loc[duplicates, columns].head()}")


def census_tables(manifest, ref):
    info, files = verified_files(manifest)
    path, = [p for p in files if p.suffix.lower() == ".csv"]
    df = pd.read_csv(path, dtype="string")
    if len(df) != info["rows"]:
        raise ValueError("Census row count differs from manifest")
    df = df.rename(columns={"SUMLEV": "level", "REGION": "region", "DIVISION": "division",
                            "STATE": "state_fips", "NAME": "area_name"})
    ids = ["level", "region", "division", "state_fips", "area_name"]
    years = {f"POPESTIMATE{y}": y for y in info["years"]}
    long = df.melt(id_vars=ids, value_vars=list(years), var_name="year", value_name="population")
    long["year"] = long["year"].map(years).astype("int64")
    long["population"] = pd.to_numeric(long["population"], errors="raise").astype("Int64")
    require_unique(long, ["year", "level", "region", "division", "state_fips"])
    if not set(long.level).issubset({"010", "020", "030", "040"}):
        raise ValueError("Unknown Census summary level")
    states = long.loc[long.level == "040"].merge(ref, on="state_fips", how="left", validate="m:1")
    if states.state_code.isna().any() or not states.area_name.eq(states.state_name).all():
        raise ValueError("Unmatched Census state name or FIPS code")
    state_cols = ["year", "state_code", "state_fips", "state_name", "region", "division", "population"]
    states = states[state_cols].sort_values(["state_code", "year"])
    require_unique(states, ["year", "state_code"])
    totals = long.loc[long.level != "040", ["year", "level", "region", "division", "area_name", "population"]]
    return states, totals.sort_values(["year", "level", "region", "division"])


def api_frame(info, files):
    if not all(valid_unit(m, info["units"].get(m)) for m in METRICS):
        raise ValueError(f"Unsupported EIA API units: {info['units']}")
    pages = [pd.DataFrame(json.loads(p.read_bytes(), parse_float=Decimal)["response"]["data"])
             for p in files if p.name.startswith("page_")]
    df = pd.concat(pages, ignore_index=True)
    if len(df) != info["rows"]:
        raise ValueError("EIA row count differs from manifest")
    for metric in METRICS:
        if not all(valid_unit(metric, unit) for unit in df[metric + "-units"].unique()):
            raise ValueError(f"Unexpected {metric} units in page")
    return df.rename(columns={"stateid": "geo_code", "sectorid": "sector_code"})[GRAIN + METRICS]


def bulk_frame(files):
    path, = files
    names = {"REV": "revenue", "SALES": "sales", "CUSTOMERS": "customers", "PRICE": "price"}
    pattern = re.compile(r"ELEC\.(REV|SALES|CUSTOMERS|PRICE)\.([A-Z]+)-([A-Z]+)\.M")
    records = {m: [] for m in METRICS}
    with ZipFile(path) as archive, archive.open("ELEC.txt") as lines:
        for line in lines:
            if not re.search(rb'"series_id"\s*:\s*"ELEC\.(REV|SALES|CUSTOMERS|PRICE)\.', line[:512]):
                continue
            series = json.loads(line, parse_float=Decimal)
            match = pattern.fullmatch(series["series_id"])
            if not match:
                continue
            code, geo, sector = match.groups()
            metric = names[code]
            if series["units"] != BULK_UNITS[metric]:
                raise ValueError(f"Unexpected bulk units for {series['series_id']}")
            for month, value in series["data"]:
                period = month[:4] + "-" + month[4:]
                if period >= START:
                    records[metric].append((period, geo, sector, value))
    frames = []
    for metric in METRICS:
        if not records[metric]:
            raise ValueError(f"No bulk observations for {metric}")
        frame = pd.DataFrame(records[metric], columns=GRAIN + [metric])
        require_unique(frame, GRAIN)
        frames.append(frame.set_index(GRAIN))
    # The bulk series have different coverage. Keep every reported key.
    return pd.concat(frames, axis=1, join="outer").reset_index()


def electricity_tables(manifest, source, ref):
    info, files = verified_files(manifest)
    df = api_frame(info, files) if source == "eia" else bulk_frame(files)
    df["period"] = pd.to_datetime(df.period, format="%Y-%m", errors="raise")
    for col in ["geo_code", "sector_code"]:
        df[col] = df[col].astype("string").str.strip().str.upper()
    require_unique(df, GRAIN)
    if set(df.sector_code) - SECTORS or set(df.geo_code) - set(ref.state_code) - REGIONS - {"US"}:
        raise ValueError("Unrecognized EIA geography or sector")
    # Keep published decimal digits through unit conversion, including large national aggregates.
    for source_col, target, multiplier, scale in [
        ("revenue", "revenue_usd", Decimal(1000000), Decimal("0.000001")),
        ("sales", "sales_mwh", Decimal(1000), Decimal("0.00000001")),
        ("price", "price_usd_per_kwh", Decimal("0.01"), Decimal("0.00000001"))
    ]:
        df[target] = df[source_col].map(
            lambda v: pd.NA if pd.isna(v) or v == "NA" else (Decimal(str(v))*multiplier).quantize(scale))
    df["customers"] = pd.to_numeric(df.customers.replace({"NA": pd.NA}), errors="raise").astype("Int64")
    df = df.drop(columns=["revenue", "sales", "price"]).sort_values(GRAIN)
    detail = df.geo_code.isin(ref.state_code) & df.sector_code.ne("ALL")
    states = df.loc[detail].rename(columns={"geo_code": "state_code"})
    states = states.merge(ref[["state_code", "state_fips"]], on="state_code", validate="m:1")
    aggregates = df.loc[~detail].copy()
    aggregates["geography_level"] = aggregates.geo_code.map(
        lambda g: "national" if g == "US" else "regional" if g in REGIONS else "state")
    end = pd.Timestamp(info["end"]) if source == "eia" else df.period.max()
    expected = pd.date_range(START, end, freq="MS")
    national = aggregates.loc[aggregates.geo_code.eq("US") & aggregates.sector_code.eq("ALL")]
    for label, periods in [("state detail", states.period), ("US/ALL", national.period)]:
        if set(periods) != set(expected):
            raise ValueError(f"Incomplete or unexpected monthly coverage for {label}")
    return states, aggregates


def quality(pop, pop_agg, energy, energy_agg, source, manifests):
    national = pop_agg.loc[pop_agg.level == "010"].set_index("year").population
    domestic = pop.loc[pop.state_code != "PR"].groupby("year").population
    state_totals = domestic.sum(min_count=51)
    pop_gap = national.subtract(state_totals)
    pop_keys = pd.MultiIndex.from_frame(pop[["year", "state_code"]])
    energy_keys = pd.MultiIndex.from_arrays([energy.period.dt.year, energy.state_code])
    unmatched = ~energy_keys.isin(pop_keys)
    measures = ["revenue_usd", "sales_mwh", "customers", "price_usd_per_kwh"]
    lines = ["# Phase 2 data quality report", "",
             f"Generated {utc_now().isoformat()}. Source files passed SHA-256 verification.", ""]
    for manifest in manifests:
        lines.append(f"- Source manifest: `{manifest.relative_to(ROOT).as_posix()}`")
    lines += ["", "## Coverage and grain", "",
              f"- Electricity source: {'EIA API v2' if source == 'eia' else 'EIA official bulk electricity archive'}.",
              f"- Monthly coverage: {energy.period.min():%Y-%m} to {energy.period.max():%Y-%m}, "
              f"{energy.period.nunique()} observed months.",
              f"- {len(energy):,} state/month/individual-sector rows across {energy.state_code.nunique()} "
              f"jurisdictions. Individual sectors present: {', '.join(sorted(energy.sector_code.unique()))}.",
              f"- {len(energy_agg):,} electricity comparison rows stored separately "
              "(national, regional, or state all-sector totals).",
              f"- Population: {pop.year.min()} through {pop.year.max()}, {len(pop):,} jurisdiction/year "
              f"rows across {pop.state_code.nunique()} jurisdictions, including Puerto Rico.",
              f"- {len(pop_agg):,} national, regional and divisional population rows stored separately.",
              "- Duplicate keys: 0. Unmatched state codes: 0.",
              f"- State/DC annual population sums versus the published U.S. total: "
              f"{int(pop_gap.eq(0).sum())} of {len(national)} years match exactly.",
              f"- {int(unmatched.sum()):,} state electricity rows lack population for the same state and year. "
              f"Years affected: {', '.join(map(str, sorted(energy.loc[unmatched, 'period'].dt.year.unique()))) or 'none'}.",
              "", "## State-sector coverage", "",
              "| Sector | Observed state/month keys | Possible state/month keys |",
              "| --- | ---: | ---: |"]
    possible = energy.state_code.nunique() * energy.period.nunique()
    for sector, count in energy.groupby("sector_code").size().items():
        lines.append(f"| {sector} | {count:,} | {possible:,} |")
    lines += ["", "## Values by output", "",
              "| Table | Measure | Null | Zero | Negative |", "| --- | --- | ---: | ---: | ---: |"]
    for name, df, cols in [("population", pop, ["population"]), ("population_aggregates", pop_agg, ["population"]),
                           ("electricity", energy, measures), ("electricity_aggregates", energy_agg, measures)]:
        for col in cols:
            s = df[col]
            lines.append(f"| {name} | {col} | {s.isna().sum():,} | {s.eq(0).sum():,} | {s.lt(0).sum():,} |")
    lines += ["", "Negative values are flagged for review and retained. Empty CSV fields represent missing values. "
              "Only observed electricity keys and published annual population estimates are exported.", ""]
    negatives = energy.loc[energy[measures].lt(0).any(axis=1)]
    for _, row in negatives.iterrows():
        for metric in measures:
            if pd.notna(row[metric]) and row[metric] < 0:
                lines.append(f"- {row.period:%Y-%m} / {row.state_code} / {row.sector_code}: "
                             f"{metric} = {row[metric]:g}.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--electricity", choices=("auto", "eia", "eia_bulk"), default="auto")
    args = parser.parse_args()
    source = args.electricity
    if source == "auto":
        source = "eia" if latest("eia") else "eia_bulk"
    census, electricity = latest("census"), latest(source)
    if not census or not electricity:
        parser.error(f"Completed Census and {source} snapshots are required")
    ref = pd.read_csv(ROOT / "data/reference/state.txt", sep="|", dtype="string").rename(
        columns={"STATE": "state_fips", "STUSAB": "state_code", "STATE_NAME": "state_name"})
    require_unique(ref, ["state_fips"])
    require_unique(ref, ["state_code"])
    pop, pop_agg = census_tables(census, ref)
    energy, energy_agg = electricity_tables(electricity, source, ref)
    report = quality(pop, pop_agg, energy, energy_agg, source, [census, electricity])
    OUTPUT.mkdir(parents=True, exist_ok=True)
    run = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
    with TemporaryDirectory(dir=OUTPUT) as tmp:
        folder = Path(tmp) / run
        folder.mkdir()
        outputs = []
        for name, df in [("population", pop), ("population_aggregates", pop_agg),
                         ("electricity", energy), ("electricity_aggregates", energy_agg)]:
            for column in ("revenue_usd", "sales_mwh", "price_usd_per_kwh"):
                if column in df:
                    df[column] = df[column].map(lambda value: format(value, "f"), na_action="ignore")
            path = folder / f"{name}.csv"
            df.to_csv(path, index=False, date_format="%Y-%m-%d")
            with path.open("rb") as stream:
                outputs.append(dict(file=path.name, rows=len(df), sha256=hashlib.file_digest(stream, "sha256").hexdigest()))
        manifest = {"sources": {src: p.relative_to(ROOT).as_posix() for src, p in
                                [("census", census), ("electricity", electricity)]}, "files": outputs}
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (folder / "quality.md").write_text(report, encoding="utf-8")
        folder.rename(OUTPUT / run)
    print(OUTPUT / run)


if __name__ == "__main__":
    main()
