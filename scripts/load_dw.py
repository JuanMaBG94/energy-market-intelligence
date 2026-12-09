"""Load one complete Phase 2 snapshot into local SQL Server with Windows authentication."""

import argparse
import csv
import hashlib
import io
import json
import re
from contextlib import closing, contextmanager
from itertools import islice
from pathlib import Path

import pyodbc


ROOT = Path(__file__).resolve().parents[1]
PROCESSED = ROOT / "data" / "processed"
DATABASE = "EnergyMarketDW"
TABLES = {
    "Electricity": ("electricity.csv",
                    "period state_code sector_code customers revenue_usd sales_mwh price_usd_per_kwh state_fips",
                    "MonthStart StateCode SectorCode Customers RevenueUSD SalesMWh PriceUSDPerKWh StateFIPS"),
    "Population": ("population.csv", "year state_code state_fips state_name region division population",
                   "PopulationYear StateCode StateFIPS StateName RegionCode DivisionCode Population"),
    "ElectricityAggregate": ("electricity_aggregates.csv",
                             "period geo_code sector_code customers revenue_usd sales_mwh price_usd_per_kwh geography_level",
                             "MonthStart GeographyCode SectorCode Customers RevenueUSD SalesMWh PriceUSDPerKWh GeographyLevel"),
    "PopulationAggregate": ("population_aggregates.csv", "year level region division area_name population",
                            "PopulationYear SummaryLevel RegionCode DivisionCode AreaName Population"),
}


def connection_string(server, database, driver):
    escaped = server.replace("}", "}}")
    return (f"DRIVER={{{driver}}};SERVER={{{escaped}}};DATABASE={database};"
            "Trusted_Connection=yes;Encrypt=yes;TrustServerCertificate=yes;APP=Energy Market Intelligence")


def lock(connection):
    connection.execute("""
        DECLARE @status int;
        EXEC @status=sys.sp_getapplock @Resource='EnergyMarketDW ETL', @LockMode='Exclusive',
            @LockOwner='Session', @LockTimeout=60000;
        IF @status<0 THROW 51000,'Could not acquire ETL lock.',1;
    """)


def run_sql(connection, name):
    script = (ROOT / "sql" / name).read_text(encoding="utf-8")
    for batch in re.split(r"^GO\s*$", script, flags=re.MULTILINE | re.IGNORECASE):
        if batch.strip():
            with closing(connection.execute(batch)) as cursor:
                while cursor.nextset():
                    pass  # Surface errors from later statements in this batch.


def stage(connection, folder, table, entry=None):
    filename, fields, columns = TABLES[table]
    fields = fields.split()
    columns = columns.split()
    sql = (f"INSERT INTO stg.{table} ({','.join(columns)}) "
           f"VALUES ({','.join('?' for _ in columns)})")
    with (folder / filename).open("rb") as raw, closing(connection.cursor()) as cur:
        if entry is not None:
            if hashlib.file_digest(raw, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError(f"Processed file differs from manifest: {filename}")
            raw.seek(0)
        reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        if sorted(reader.fieldnames or []) != sorted(fields):
            raise ValueError(f"Unexpected columns in {filename}")
        cur.execute(f"DELETE FROM stg.{table}")
        cur.fast_executemany = True
        # Bind CSV text explicitly so a leading NULL never determines the batch type.
        cur.setinputsizes([(pyodbc.SQL_WVARCHAR, 128, 0)] * len(columns))
        def rows():
            for row in reader:
                if None in row or None in row.values():
                    raise ValueError(f"Unexpected field count in {filename} at line {reader.line_num}")
                yield tuple(row[field] or None for field in fields)

        records = rows()
        count = 0
        while batch := list(islice(records, 1000)):
            cur.executemany(sql, batch)
            count += len(batch)
        if not count or cur.execute(f"SELECT COUNT_BIG(*) FROM stg.{table}").fetchval() != count:
            raise ValueError(f"Staging row count mismatch for {filename}")
        if entry is not None and count != entry["rows"]:
            raise ValueError(f"Processed row count differs from manifest: {filename}")
        return count


def sql_driver():
    for version in (18, 17):
        driver = f"ODBC Driver {version} for SQL Server"
        if driver in pyodbc.drivers():
            return driver
    raise RuntimeError("Install Microsoft ODBC Driver 18 or 17 for SQL Server")


@contextmanager
def warehouse(server, driver):
    with closing(pyodbc.connect(connection_string(server, "master", driver), autocommit=True, timeout=10)) as master:
        lock(master)
        if master.execute("SELECT DB_ID(?)", DATABASE).fetchval() is None:
            master.execute("CREATE DATABASE EnergyMarketDW")
    with closing(pyodbc.connect(connection_string(server, DATABASE, driver), autocommit=False, timeout=10)) as db:
        lock(db)
        db.execute("SET XACT_ABORT ON; SET NOCOUNT ON;")
        run_sql(db, "01_schema.sql")
        run_sql(db, "05_powerbi_views.sql")
        db.commit()
        yield db


def load_locked(db, folder, verify=None):
    # Holding the session lock proves any prior 'running' entry was interrupted.
    db.execute("""UPDATE audit.LoadRun SET Status='failed', FinishedUTC=SYSUTCDATETIME(),
                  ErrorMessage='Previous loader disconnected before completion.' WHERE Status='running'""")
    run_id = db.execute("""INSERT audit.LoadRun(SnapshotID,Status) OUTPUT inserted.RunID
                           VALUES (?,'running')""", folder.name).fetchval()
    db.commit()
    try:
        entries = {}
        manifest = folder / "manifest.json"
        if manifest.exists():
            files = json.loads(manifest.read_bytes())["files"]
            entries = {item["file"]: item for item in files}
            if len(files) != len(TABLES) or set(entries) != {t[0] for t in TABLES.values()}:
                raise ValueError("Incomplete processed file manifest")
        counts = {name: stage(db, folder, name, entries.get(fields[0])) for name, fields in TABLES.items()}
        run_sql(db, "02_load.sql")
        facts = db.execute("""SELECT (SELECT COUNT_BIG(*) FROM dw.FactElectricitySales),
                               (SELECT COUNT_BIG(*) FROM dw.FactPopulation)""").fetchone()
        if tuple(facts) != (counts["Electricity"], counts["Population"]):
            raise ValueError("Fact counts differ from staging")
        if verify is not None:
            verify(db)
        db.execute("""UPDATE audit.LoadRun SET Status='succeeded', FinishedUTC=SYSUTCDATETIME(),
                   ElectricityRows=?,PopulationRows=?,ElectricityAggregateRows=?,PopulationAggregateRows=?
                   WHERE RunID=?""", counts["Electricity"], counts["Population"], counts["ElectricityAggregate"],
                   counts["PopulationAggregate"], run_id)
        db.commit()
    except Exception as exc:
        db.rollback()
        db.execute("""UPDATE audit.LoadRun SET Status='failed',FinishedUTC=SYSUTCDATETIME(),ErrorMessage=?
                   WHERE RunID=?""", str(exc)[:2000], run_id)
        db.commit()
        raise
    print(f"{DATABASE} / run {run_id} / snapshot {folder.name}: {counts}")
    return run_id


def load(server, driver, folder):
    with warehouse(server, driver) as db:
        return load_locked(db, folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default="localhost", help="Local SQL Server instance")
    parser.add_argument("--snapshot", help="Phase 2 UTC snapshot ID (defaults to latest complete run)")
    args = parser.parse_args()
    ids = sorted(p.parent.name for p in PROCESSED.glob("*/quality.md")
                 if re.fullmatch(r"\d{8}T\d{12}Z", p.parent.name))
    snapshot = args.snapshot or (ids[-1] if ids else None)
    if snapshot not in ids:
        parser.error("No matching completed Phase 2 snapshot")
    load(args.server, sql_driver(), PROCESSED / snapshot)


if __name__ == "__main__":
    main()
