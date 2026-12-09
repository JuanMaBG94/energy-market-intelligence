IF SCHEMA_ID('stg') IS NULL EXEC('CREATE SCHEMA stg AUTHORIZATION dbo');
IF SCHEMA_ID('dw') IS NULL EXEC('CREATE SCHEMA dw AUTHORIZATION dbo');
IF SCHEMA_ID('rpt') IS NULL EXEC('CREATE SCHEMA rpt AUTHORIZATION dbo');
IF SCHEMA_ID('audit') IS NULL EXEC('CREATE SCHEMA audit AUTHORIZATION dbo');
GO
IF OBJECT_ID('audit.LoadRun','U') IS NULL
CREATE TABLE audit.LoadRun (
    RunID bigint IDENTITY PRIMARY KEY,
    SnapshotID varchar(32) NOT NULL,
    StartedUTC datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    FinishedUTC datetime2,
    Status varchar(12) NOT NULL CHECK (Status IN ('running','succeeded','failed')),
    ElectricityRows int, PopulationRows int,
    ElectricityAggregateRows int, PopulationAggregateRows int,
    ErrorMessage nvarchar(2000)
);

IF OBJECT_ID('stg.Electricity','U') IS NULL
CREATE TABLE stg.Electricity (
    MonthStart date NOT NULL CHECK (DAY(MonthStart)=1), StateCode char(2) NOT NULL,
    SectorCode varchar(3) NOT NULL CHECK (SectorCode IN ('COM','IND','RES','TRA','OTH')),
    Customers bigint, RevenueUSD decimal(23,6), SalesMWh decimal(22,8),
    PriceUSDPerKWh decimal(16,8), StateFIPS char(2) NOT NULL,
    PRIMARY KEY (MonthStart,StateCode,SectorCode)
);
IF OBJECT_ID('stg.Population','U') IS NULL
CREATE TABLE stg.Population (
    PopulationYear smallint NOT NULL, StateCode char(2) NOT NULL, StateFIPS char(2) NOT NULL,
    StateName nvarchar(80) NOT NULL, RegionCode varchar(2) NOT NULL, DivisionCode varchar(2) NOT NULL,
    Population bigint, PRIMARY KEY (PopulationYear,StateCode)
);
IF OBJECT_ID('stg.ElectricityAggregate','U') IS NULL
CREATE TABLE stg.ElectricityAggregate (
    MonthStart date NOT NULL, GeographyCode varchar(8) NOT NULL, SectorCode varchar(3) NOT NULL,
    Customers bigint, RevenueUSD decimal(23,6), SalesMWh decimal(22,8), PriceUSDPerKWh decimal(16,8),
    GeographyLevel varchar(12) NOT NULL CHECK (GeographyLevel IN ('state','regional','national')),
    PRIMARY KEY (MonthStart,GeographyCode,SectorCode),
    CHECK (GeographyLevel <> 'state' OR SectorCode = 'ALL')
);
IF OBJECT_ID('stg.PopulationAggregate','U') IS NULL
CREATE TABLE stg.PopulationAggregate (
    PopulationYear smallint NOT NULL, SummaryLevel char(3) NOT NULL,
    RegionCode varchar(2) NOT NULL, DivisionCode varchar(2) NOT NULL,
    AreaName nvarchar(80) NOT NULL, Population bigint,
    PRIMARY KEY (PopulationYear,SummaryLevel,RegionCode,DivisionCode)
);
IF OBJECT_ID('dw.DimDate','U') IS NULL
CREATE TABLE dw.DimDate (
    CalendarDate date PRIMARY KEY,
    CalendarYear AS YEAR(CalendarDate) PERSISTED,
    CalendarQuarter AS DATEPART(quarter,CalendarDate) PERSISTED,
    MonthNumber AS MONTH(CalendarDate) PERSISTED,
    YearMonth AS CONVERT(char(7),CalendarDate,126) PERSISTED
);
IF OBJECT_ID('dw.DimState','U') IS NULL
CREATE TABLE dw.DimState (
    StateCode char(2) PRIMARY KEY, StateFIPS char(2) NOT NULL UNIQUE,
    StateName nvarchar(80) NOT NULL, RegionCode varchar(2) NOT NULL,
    RegionName nvarchar(80), DivisionCode varchar(2) NOT NULL, DivisionName nvarchar(80)
);
IF OBJECT_ID('dw.DimSector','U') IS NULL
CREATE TABLE dw.DimSector (
    SectorCode varchar(3) PRIMARY KEY CHECK (SectorCode IN ('COM','IND','RES','TRA','OTH')),
    SectorName varchar(30) NOT NULL UNIQUE
);
IF OBJECT_ID('dw.FactElectricitySales','U') IS NULL
BEGIN
    CREATE TABLE dw.FactElectricitySales (
        MonthStart date NOT NULL REFERENCES dw.DimDate(CalendarDate) CHECK (DAY(MonthStart)=1),
        StateCode char(2) NOT NULL REFERENCES dw.DimState(StateCode),
        SectorCode varchar(3) NOT NULL REFERENCES dw.DimSector(SectorCode),
        RevenueUSD decimal(23,6), SalesMWh decimal(22,8), Customers bigint,
        PriceUSDPerKWh decimal(16,8),
        PRIMARY KEY (MonthStart,StateCode,SectorCode)
    );
    CREATE INDEX IX_Electricity_StateSectorMonth ON dw.FactElectricitySales(StateCode,SectorCode,MonthStart)
        INCLUDE (RevenueUSD,SalesMWh,Customers,PriceUSDPerKWh);
END;
IF OBJECT_ID('dw.FactPopulation','U') IS NULL
BEGIN
    CREATE TABLE dw.FactPopulation (
        YearStart date NOT NULL REFERENCES dw.DimDate(CalendarDate) CHECK (MONTH(YearStart)=1 AND DAY(YearStart)=1),
        PopulationYear AS YEAR(YearStart) PERSISTED,
        StateCode char(2) NOT NULL REFERENCES dw.DimState(StateCode),
        Population bigint CHECK (Population >= 0),
        PRIMARY KEY (YearStart,StateCode)
    );
    CREATE INDEX IX_Population_StateYear ON dw.FactPopulation(StateCode,YearStart) INCLUDE (Population);
END;
GO
CREATE OR ALTER VIEW rpt.MonthlyStateMarket AS
SELECT MonthStart, StateCode, COUNT_BIG(*) AS ReportedSectorRows,
       SUM(RevenueUSD) AS ReportedRevenueUSD, SUM(SalesMWh) AS ReportedSalesMWh,
       CASE WHEN COUNT_BIG(Customers)=COUNT_BIG(*) THEN SUM(Customers) END AS MonthlyCustomerAccounts,
       COUNT_BIG(*)-COUNT_BIG(Customers) AS MissingCustomerRows,
       CAST(SUM(CASE WHEN SalesMWh IS NOT NULL THEN RevenueUSD END) /
           NULLIF(SUM(CASE WHEN RevenueUSD IS NOT NULL THEN SalesMWh END),0)
           / 1000.0 AS decimal(16,8)) AS WeightedPriceUSDPerKWh
FROM dw.FactElectricitySales
GROUP BY MonthStart,StateCode;
GO
CREATE OR ALTER VIEW rpt.StateAnnualConsumptionPerCapita AS
WITH annual AS (
    SELECT GeographyCode AS StateCode, YEAR(MonthStart) AS CalendarYear, SUM(SalesMWh) AS SalesMWh
    FROM stg.ElectricityAggregate
    WHERE GeographyLevel='state' AND SectorCode='ALL' AND DAY(MonthStart)=1
    GROUP BY GeographyCode,YEAR(MonthStart)
    HAVING COUNT(SalesMWh)=12
)
SELECT a.StateCode,a.CalendarYear,a.SalesMWh,p.Population,
       CAST(CAST(a.SalesMWh AS decimal(24,8)) / NULLIF(p.Population,0) AS decimal(16,8)) AS MWhPerCapita
FROM annual a JOIN dw.FactPopulation p
    ON p.StateCode=a.StateCode AND p.PopulationYear=a.CalendarYear
WHERE p.Population>0;
