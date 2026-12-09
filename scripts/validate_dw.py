"""Reload a snapshot twice, reconcile its original observations, and publish Phase 4 evidence."""

import argparse
import csv
import hashlib
import json
import re
from decimal import Decimal, ROUND_HALF_UP
from tempfile import NamedTemporaryFile
from pathlib import Path
from zipfile import ZipFile

from load_dw import DATABASE, PROCESSED, ROOT, load_locked, sql_driver, warehouse
from extract import valid_unit
from transform import BULK_UNITS, verified_files


METRICS = ("revenue", "sales", "customers", "price")
FACTORS = (Decimal(1000000), Decimal(1000), Decimal(1), Decimal("0.01"))
SCALES = tuple(Decimal(n) for n in ("0.000001", "0.00000001", "1", "0.00000001"))


def scaled(value, index):
    if value in (None, "NA", ""):
        return None
    return (Decimal(str(value)) * FACTORS[index]).quantize(SCALES[index])


def source_energy(manifest):
    info, files = verified_files(manifest)
    records = {}
    if manifest.parent.parent.name == "eia":
        if not all(valid_unit(m, info["units"].get(m)) for m in METRICS):
            raise ValueError("Unexpected source API units")
        for file in files:
            if file.name.startswith("page_"):
                for row in json.loads(file.read_bytes(), parse_float=Decimal)["response"]["data"]:
                    key = row["period"], row["stateid"], row["sectorid"]
                    if any(not valid_unit(m, row.get(m + "-units")) for m in METRICS):
                        raise ValueError(f"Unexpected source API units for {key}")
                    if key in records:
                        raise ValueError(f"Repeated API key {key}")
                    records[key] = [scaled(row[m], i) for i, m in enumerate(METRICS)]
        if info["rows"] != len(records):
            raise ValueError("EIA API manifest count mismatch")
    else:
        metric_codes = ("REV", "SALES", "CUSTOMERS", "PRICE")
        with ZipFile(files[0]) as archive, archive.open("ELEC.txt") as stream:
            for line in stream:
                if not re.search(rb'"ELEC\.(REV|SALES|CUSTOMERS|PRICE)\.', line[:512]):
                    continue
                series = json.loads(line, parse_float=Decimal)
                match = re.fullmatch(r"ELEC\.(REV|SALES|CUSTOMERS|PRICE)\.([A-Z]+)-([A-Z]+)\.M",
                                     series.get("series_id", ""))
                if not match:
                    continue
                code, area, sector = match.groups()
                index = metric_codes.index(code)
                if series["units"] != BULK_UNITS[METRICS[index]]:
                    raise ValueError(f"Unexpected units for {series['series_id']}")
                for month, value in series["data"]:
                    if month >= "202001":
                        key = (month[:4] + "-" + month[4:], area, sector)
                        records.setdefault(key, [None]*4)[index] = scaled(value, index)
    return records


def source_population(manifest):
    info, files = verified_files(manifest)
    path, = [p for p in files if p.suffix.lower()==".csv"]
    records = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != info["rows"]:
        raise ValueError("Census manifest count mismatch")
    for row in rows:
        for year in info["years"]:
            key = (year, row["SUMLEV"], row["REGION"], row["DIVISION"], row["STATE"])
            if key in records:
                raise ValueError(f"Repeated Census key {key}")
            value = row[f"POPESTIMATE{year}"]
            records[key] = int(value) if value else None
    return records, len(rows)


def reconcile(db, energy, population):
    electricity_sql = """
        SELECT MonthStart,StateCode,SectorCode,RevenueUSD,SalesMWh,Customers,PriceUSDPerKWh
        FROM dw.FactElectricitySales
        UNION ALL SELECT MonthStart,GeographyCode,SectorCode,RevenueUSD,SalesMWh,Customers,PriceUSDPerKWh
        FROM stg.ElectricityAggregate"""
    seen = set()
    for month, geo, sector, *values in db.execute(electricity_sql):
        key = (month.isoformat()[:7], geo, sector)
        if key in seen or energy.get(key) != values:
            raise ValueError(f"Electricity reconciliation {key}: source {energy.get(key)}, SQL {values}")
        seen.add(key)
    if seen != energy.keys():
        raise ValueError(f"Missing EIA keys: {list(energy.keys()-seen)[:5]}")
    pop_sql = """
        SELECT p.PopulationYear,'040',s.RegionCode,s.DivisionCode,s.StateFIPS,p.Population
        FROM dw.FactPopulation p JOIN dw.DimState s ON s.StateCode=p.StateCode
        UNION ALL SELECT PopulationYear,SummaryLevel,RegionCode,DivisionCode,'00',Population
        FROM stg.PopulationAggregate"""
    seen.clear()
    for year, level, region, division, state, value in db.execute(pop_sql):
        key = (year, level, region, division, state)
        if key in seen or key not in population or population[key] != value:
            raise ValueError(f"Census reconciliation failed for {key}")
        seen.add(key)
    if seen != population.keys():
        raise ValueError("Missing Census keys")


def annual_per_capita(energy, population):
    with (ROOT / "data/reference/state.txt").open(encoding="utf-8-sig") as f:
        postal = {row["STATE"]: row["STUSAB"] for row in csv.DictReader(f, delimiter="|")}
    expected = {}
    for (year, level, _, _, fips), residents in population.items():
        if level != "040" or not residents or residents < 0:
            continue
        state = postal[fips]
        months = [energy.get((f"{year}-{month:02d}", state, "ALL")) for month in range(1, 13)]
        if all(row is not None and row[1] is not None for row in months):
            sales = sum(row[1] for row in months)
            rate = (sales / residents).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
            expected[state, year] = sales, residents, rate
    return expected


def result_sets(db, filename):
    text = (ROOT / "sql" / filename).read_text(encoding="utf-8")
    result = []
    for sql in re.split(r"^GO\s*$", text, flags=re.MULTILINE | re.IGNORECASE):
        if sql.strip():
            cursor = db.execute(sql)
            result.append(([col[0] for col in cursor.description], list(cursor.fetchall())))
    return result


def table(result):
    columns, rows = result
    return ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"]*len(columns)) + " |",
            *["| " + " | ".join("—" if v is None else str(v) for v in row) + " |" for row in rows]]


def fingerprint(db):
    hashes = {}
    for name, order in [
        ("stg.Electricity","MonthStart,StateCode,SectorCode"), ("stg.Population","PopulationYear,StateCode"),
        ("stg.ElectricityAggregate","MonthStart,GeographyCode,SectorCode"),
        ("stg.PopulationAggregate","PopulationYear,SummaryLevel,RegionCode,DivisionCode"),
        ("dw.DimDate","CalendarDate"), ("dw.DimState","StateCode"), ("dw.DimSector","SectorCode"),
        ("dw.FactElectricitySales","MonthStart,StateCode,SectorCode"), ("dw.FactPopulation","YearStart,StateCode")]:
        digest = hashlib.sha256()
        for row in db.execute(f"SELECT * FROM {name} ORDER BY {order}"):
            digest.update(json.dumps(tuple(row), default=str).encode() + b"\n")
        hashes[name] = digest.hexdigest()
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default="localhost")
    parser.add_argument("--snapshot", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"\d{8}T\d{12}Z", args.snapshot):
        parser.error("Invalid snapshot ID")
    folder = PROCESSED / args.snapshot
    manifest = folder / "manifest.json"
    if manifest.exists():
        sources = json.loads(manifest.read_bytes())["sources"]
        census, eia = ROOT / sources["census"], ROOT / sources["electricity"]
    else:  # Older snapshots record the source paths in the quality report.
        census, eia = [ROOT / p for p in re.findall(r"Source manifest: `([^`]+)`",
                       (folder / "quality.md").read_text(encoding="utf-8"))]
    population, census_rows = source_population(census)
    energy = source_energy(eia)
    per_capita = annual_per_capita(energy, population)
    first_hashes = None
    runs = []
    def verify(db):
        checks, _, _ = result_sets(db, "03_validate.sql")
        if any(row.Violations for row in checks[1]):
            raise ValueError(f"SQL validation failed: {checks[1]}")
        reconcile(db, energy, population)
        actual = {(state, year): (sales, residents, rate) for state, year, sales, residents, rate in
                  db.execute("""SELECT StateCode,CalendarYear,SalesMWh,Population,MWhPerCapita
                                FROM rpt.StateAnnualConsumptionPerCapita""")}
        if actual != per_capita:
            raise ValueError("Annual per-capita KPI differs from published state sales or population")
        if first_hashes is not None and fingerprint(db) != first_hashes:
            raise ValueError("Repeat load changed staging or warehouse data")

    with warehouse(args.server, sql_driver()) as db:
        for _ in range(2):
            run_id = load_locked(db, folder, verify=verify)
            run = db.execute("""SELECT RunID,SnapshotID,Status,ElectricityRows,PopulationRows,
                              ElectricityAggregateRows,PopulationAggregateRows FROM audit.LoadRun WHERE RunID=?""", run_id).fetchone()
            if run.RunID != run_id or run.SnapshotID != args.snapshot or run.Status != "succeeded":
                raise ValueError("Unexpected audit run")
            runs.append(run.RunID)
            if first_hashes is None:
                first_hashes = fingerprint(db)
        checks, residuals, gaps = result_sets(db, "03_validate.sql")
        kpis = result_sets(db, "04_kpis.sql")
    if runs[0] == runs[1] or not kpis[0][1] or not kpis[1][1] or (per_capita and not kpis[2][1]):
        raise ValueError("Missing audit or KPI results")
    def largest_gap(column, unit):
        available = [r for r in residuals[1] if getattr(r, column) is not None]
        if not available:
            return f"{unit}: sin meses comparables."
        row = max(available, key=lambda r: abs(getattr(r, column)))
        return f"{unit}: {getattr(row, column):,.2f} en {row.MonthStart:%Y-%m}."
    lines = ["# Validación del warehouse eléctrico", "",
             f"Ejecución `{args.snapshot}`. Base `{DATABASE}`. Cargas de auditoría {runs[0]} y {runs[1]}.",
             "", "## Conciliación con originales", "",
             f"- EIA: {len(energy):,} claves mes/geografía/sector observadas desde enero de 2020. "
             f"{run.ElectricityRows:,} filas en la tabla de hechos y {run.ElectricityAggregateRows:,} agregadas en staging.",
             "- Se compararon ingresos (millones USD × 1.000.000), energía (millones kWh × 1.000 = MWh), "
             "clientes y precios (centavos/kWh ÷ 100 = USD/kWh) a la escala decimal de SQL. Coinciden las claves, valores y nulos.",
             f"- Census: {census_rows} filas de origen, {len(population)} observaciones anuales. "
             f"{run.PopulationRows} estatales o territoriales y {run.PopulationAggregateRows} agregadas. Todas coinciden.",
             f"- Las {len(per_capita)} observaciones de ventas por habitante coinciden a ocho decimales "
             "con los doce totales estatales mensuales y la población del mismo año.",
             f"- Las {len(first_hashes)} tablas de staging y del modelo conservaron el mismo SHA-256 de contenido ordenado en ambas cargas.",
             f"- Manifiestos: `{eia.relative_to(ROOT).as_posix()}` y `{census.relative_to(ROOT).as_posix()}`.",
             "", "## Integridad en SQL Server", "", *table(checks), "",
             "## Indicadores", "",
             "Acumulado nacional hasta el mismo mes de cada año. El precio se pondera por volumen y las cuentas se promedian por mes.",
             "", *table(kpis[0]), "", "Participación sectorial en los ingresos nacionales del último mes.", "",
             *table(kpis[1]), "", "Cinco jurisdicciones con mayor venta eléctrica por habitante (MWh) en el último año elegible.",
             "", *table(kpis[2]), "", "## Conciliación mensual nacional", "",
             "Diferencias entre la suma del detalle estatal disponible y el total nacional publicado por la EIA. "
             "Las columnas Missing cuentan campos nulos en las filas observadas. El precio implícito usa pares conocidos de ingresos y ventas. "
             "Para cifras oficiales nacionales, las consultas de KPI usan la serie US/ALL.", "",
             "Diferencias de mayor magnitud entre los meses comparables (detalle menos total). "
             + largest_gap("SalesDeltaMWh", "MWh") + " " + largest_gap("RevenueDeltaUSD", "USD"),
             "", "Observaciones con ingresos o ventas ausentes en esos meses.", "", *table(gaps), "",
             "Diferencias por mes.", "", *table(residuals), ""]
    report = ROOT / "reports" / "phase4-validation.md"
    report.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=report.parent, mode="w", encoding="utf-8", delete=False) as pending:
        pending.write("\n".join(lines))
    Path(pending.name).replace(report)
    print(report)


if __name__ == "__main__":
    main()
