-- All statements share the transaction that replaced staging.
IF NOT EXISTS (SELECT 1 FROM stg.Population) OR NOT EXISTS (SELECT 1 FROM stg.Electricity)
    THROW 51001,'Empty fact input.',1;
IF EXISTS (SELECT StateCode,StateFIPS FROM stg.Electricity
           EXCEPT SELECT StateCode,StateFIPS FROM stg.Population)
    THROW 51002,'Electricity state or FIPS code missing from Census.',1;

-- A processed snapshot is a full replacement, including any revised observations.
DELETE FROM dw.FactElectricitySales;
DELETE FROM dw.FactPopulation;
DELETE FROM dw.DimState;
DELETE FROM dw.DimSector;

WITH recent AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY StateCode ORDER BY PopulationYear DESC) AS seq
    FROM stg.Population
)
INSERT INTO dw.DimState(StateCode,StateFIPS,StateName,RegionCode,RegionName,DivisionCode,DivisionName)
SELECT s.StateCode,s.StateFIPS,s.StateName,s.RegionCode,r.AreaName,s.DivisionCode,d.AreaName
FROM recent s
LEFT JOIN stg.PopulationAggregate r ON r.PopulationYear=s.PopulationYear
    AND r.SummaryLevel='020' AND r.RegionCode=s.RegionCode
LEFT JOIN stg.PopulationAggregate d ON d.PopulationYear=s.PopulationYear
    AND d.SummaryLevel='030' AND d.DivisionCode=s.DivisionCode AND d.RegionCode=s.RegionCode
WHERE s.seq=1;

INSERT INTO dw.DimSector(SectorCode,SectorName)
SELECT DISTINCT SectorCode, CASE SectorCode WHEN 'COM' THEN 'Commercial' WHEN 'IND' THEN 'Industrial'
    WHEN 'RES' THEN 'Residential' WHEN 'TRA' THEN 'Transportation' WHEN 'OTH' THEN 'Other' END
FROM stg.Electricity;

DECLARE @first date, @last date;
SELECT @first=DATEFROMPARTS(MIN(y),1,1), @last=DATEFROMPARTS(MAX(y),12,31)
FROM (SELECT YEAR(MonthStart) AS y FROM stg.Electricity UNION ALL SELECT PopulationYear FROM stg.Population) years;
DELETE FROM dw.DimDate WHERE CalendarDate < @first OR CalendarDate > @last;
WITH days AS (
    SELECT @first AS day_value
    UNION ALL SELECT DATEADD(day,1,day_value) FROM days WHERE day_value<@last
)
INSERT INTO dw.DimDate(CalendarDate)
SELECT day_value FROM days WHERE NOT EXISTS (SELECT 1 FROM dw.DimDate WHERE CalendarDate=day_value)
OPTION (MAXRECURSION 0);

INSERT INTO dw.FactElectricitySales(MonthStart,StateCode,SectorCode,RevenueUSD,SalesMWh,Customers,PriceUSDPerKWh)
SELECT MonthStart,StateCode,SectorCode,RevenueUSD,SalesMWh,Customers,PriceUSDPerKWh FROM stg.Electricity;
INSERT INTO dw.FactPopulation(YearStart,StateCode,Population)
SELECT DATEFROMPARTS(PopulationYear,1,1),StateCode,Population FROM stg.Population;
