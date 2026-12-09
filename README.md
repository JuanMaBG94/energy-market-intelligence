# Energy Market Intelligence

Why did U.S. electricity retailers earn more revenue when the volume they sold grew much more slowly? This Power BI report follows that question from the national market down to individual states and customer sectors. It uses monthly retail sales from the U.S. Energy Information Administration (EIA) and annual population estimates from the U.S. Census Bureau.

Download the Power BI file and start on *Introducción*. The report includes the imported data and opens without a local SQL Server. Refreshing it uses the warehouse described below. [Download the dashboard (.pbix)](powerbi/Energy%20Market%20Intelligence.pbix?raw=true)

| Business question | Finding in this edition | Report page |
| --- | --- | --- |
| What drove national revenue growth? | In January–September 2026, revenue rose **8.65%** year over year and volume rose **2.39%**. The volume-weighted price increased from **13.57 to 14.40 cents/kWh**. | Executive Overview |
| Which states lead when population is taken into account? | In 2025, **Texas** led by total electricity sold (**533.26 million MWh**). **North Dakota** led by sales per resident (**37.88 MWh**), a figure that includes business and industrial use. | Regional Market Analysis |
| How much revenue comes from residential customers? | Residential customers accounted for **47.45%** of U.S. retail electricity revenue in September 2026. Their weighted price was **18.17 cents/kWh**, compared with **9.52** for industrial customers. | Customer & Pricing Analysis |

The [SQL validation results](reports/phase4-validation.md) and the [report guide in Spanish](reports/phase5-power-bi.md) include the periods, measures and checks behind these figures.

I built the initial Power BI report and wanted first-time readers to be able to choose a business question from the opening page. I used Codex to help implement the Python and SQL pipeline, check the KPIs and refine the final report.

## Run on Windows

From the project root, install the Python dependencies and set `EIA_API_KEY` in a local `.env` file. A sample is available in `.env.example`. The public demo key has a small shared quota. [EIA API registration](https://www.eia.gov/opendata/register.php)

```powershell
python -m pip install -r requirements.txt
python scripts/extract.py
```

Use `--source census` or `--source eia` to refresh just one source. Each completed snapshot is stored in `data/raw/<source>/<UTC run ID>/`. Its manifest lists the source URLs, retrieval times, file sizes, SHA-256 hashes and row counts. Run logs are in `logs/`.

An interrupted EIA download keeps verified pages and the original reporting cutoff in a directory ending in `.partial`. Pass its run ID without that suffix to resume after a network or quota interruption. If EIA echoes a private API key, the extractor redacts it from the request metadata before archiving the response. The observation data are preserved.

```powershell
python scripts/extract.py --source eia --resume-eia <UTC-run-ID>
```

## Source coverage

The EIA extractor requests monthly data from January 2020 through the end period reported by the retail-sales route. It checks the units against the route metadata, reconciles pagination to the API total, and verifies month coverage and unique month/geography/sector keys. The original pages retain aggregate geographies, aggregate sectors and null values for subsequent transformation. [EIA API documentation](https://www.eia.gov/opendata/documentation.php)

| EIA field | Source unit |
| --- | --- |
| revenue | Million U.S. dollars |
| sales | Million kilowatt-hours |
| customers | Number of customers |
| price | U.S. cents per kilowatt-hour |

The Census extractor discovers the newest compatible NST-EST*-ALLDATA CSV from vintage 2025 onward. It checks for annual population columns beginning in 2020 and retains all geographic summary levels in the original CSV. The catalog HTML is archived alongside the CSV. [Census Bureau population estimates](https://www.census.gov/data/datasets/time-series/demo/popest/2020s-state-total.html)

## Data transformation

Run `python scripts/transform.py` with Python 3.11 or newer. The script selects the latest complete Census and retail-sales API snapshots and verifies their file hashes. If an API snapshot is unavailable, it can use the official EIA bulk archive. To download that archive and select it explicitly, run the following commands. [EIA bulk files](https://www.eia.gov/opendata/bulkfiles.php)

```powershell
python scripts/extract.py --source eia_bulk
python scripts/transform.py --electricity eia_bulk
```

Each completed run writes four CSVs, a quality report and a manifest under `data/processed/<UTC run ID>/`. The manifest records source paths, CSV row counts and SHA-256 hashes. The loader verifies these before committing the refresh. Older runs without processed manifests still support source reconciliation with the phase 4 validator. Read FIPS codes as two-character text when importing the files. The state reference in `data/reference/state.txt` contains the Census mapping between FIPS and postal abbreviations. [Census state codes](https://www2.census.gov/geo/docs/reference/state.txt)

| Output | Grain and intended use |
| --- | --- |
| electricity.csv | Observed month, state/DC and individual sector. Revenue in USD, sales in MWh, monthly customer accounts and published price in USD/kWh. |
| electricity_aggregates.csv | Monthly national and regional series plus state all-sector totals for comparisons. Select one geography level and one sector scope when using this table. |
| population.csv | One published annual estimate per jurisdiction, including Puerto Rico. Use the matching state and year for per-capita metrics. |
| population_aggregates.csv | Published annual U.S., Census region and division totals. |
| quality.md | Input manifests, coverage, key checks, nulls, zeros, negative values and population reconciliation. |

The bulk path combines the four series on their observed keys. Series availability can differ by state, sector and measure. Missing observations are left blank. A month with no series for a state/sector has no output row.

## SQL Server warehouse

Run the loader from the project root to create and refresh `EnergyMarketDW` on the local default SQL Server instance. It uses Windows authentication and Microsoft ODBC Driver 18 or 17. The initial database creation requires the Windows account to have database creation rights. The local connection uses encryption and trusts the instance certificate.

```powershell
python scripts/load_dw.py
```

Use `--server` for a named local instance or `--snapshot` for a specific processed run. The loader serializes writers, stages all four input files, refreshes the dimensions and facts, and commits the data and audit counts together. On failure it rolls back the data transaction and records the error in `audit.LoadRun`.

| Object | Grain and keys |
| --- | --- |
| dw.DimDate | One row per calendar day for the covered calendar years. |
| dw.DimState | One row per Census jurisdiction with postal code, FIPS, region and division. |
| dw.DimSector | One row per observed individual sector. |
| dw.FactElectricitySales | MonthStart, StateCode, SectorCode. Each month is keyed by its first day. |
| dw.FactPopulation | YearStart, StateCode. January 1 is the calendar relationship key for an annual estimate. |
| rpt.MonthlyStateMarket | One row per state and month. Reported revenue and sales sum available values. Weighted price uses matched revenue and volume. Monthly accounts are blank if any reported sector row lacks a count. |
| rpt.StateAnnualConsumptionPerCapita | Annual MWh per resident from published state all-sector totals. Requires twelve monthly sales values and a positive population estimate for the same state and year. |

The `stg` schema retains the original geographic and sector totals for reconciliation. Both fact tables reference the shared calendar and state dimensions. Only electricity references the sector dimension.

## Warehouse validation

For the official bulk-data pipeline, refresh both sources, transform them, then pass the UTC folder name printed by the transformation to the validator.

```powershell
python scripts/extract.py --source census
python scripts/extract.py --source eia_bulk
python scripts/transform.py --electricity eia_bulk
python scripts/validate_dw.py --snapshot <UTC-snapshot-ID>
```

The validator holds a single warehouse lock across both reloads. Before committing each load, it reconciles the original source observations, including nulls, decimal unit conversions and aggregate rows. The second load must also reproduce the SHA-256 hashes of all nine staging and warehouse tables. A successful run writes [the validation report](reports/phase4-validation.md) with both audit IDs, integrity checks, monthly national reconciliation and KPI results.

In SSMS, select `EnergyMarketDW` and run [the integrity and reconciliation queries](sql/03_validate.sql) or [the KPI queries](sql/04_kpis.sql). Published U.S. totals cover the national market even when some state-sector observations have missing values. Year-over-year comparisons use identical calendar months, and annual per-capita results require same-year population.

## Power BI report and measures

Open the [completed Power BI Desktop report](powerbi/Energy%20Market%20Intelligence.pbix) to explore national trends, regional rankings and sector pricing. The file includes the imported data through September 2026 and annual population through 2025. The [build guide in Spanish](reports/phase5-power-bi.md) documents the six reporting objects, relationships, filters and visuals. Run the [DAX measures and verification queries](powerbi/medidas.dax) in DAX query view to check the figures. The loader installs the [national reporting views](sql/05_powerbi_views.sql) automatically.
