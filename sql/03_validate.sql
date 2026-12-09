-- Run in EnergyMarketDW. Each check returns the number of violations.
SELECT 'electricity duplicate keys' AS CheckName, COUNT_BIG(*) AS Violations
FROM (SELECT MonthStart,StateCode,SectorCode FROM dw.FactElectricitySales
      GROUP BY MonthStart,StateCode,SectorCode HAVING COUNT_BIG(*)>1) d
UNION ALL SELECT 'population duplicate keys',COUNT_BIG(*)
FROM (SELECT PopulationYear,StateCode FROM dw.FactPopulation
      GROUP BY PopulationYear,StateCode HAVING COUNT_BIG(*)>1) d
UNION ALL SELECT 'electricity orphan keys',COUNT_BIG(*) FROM dw.FactElectricitySales f
LEFT JOIN dw.DimDate d ON f.MonthStart=d.CalendarDate
LEFT JOIN dw.DimState s ON f.StateCode=s.StateCode
LEFT JOIN dw.DimSector t ON f.SectorCode=t.SectorCode
WHERE d.CalendarDate IS NULL OR s.StateCode IS NULL OR t.SectorCode IS NULL
UNION ALL SELECT 'population orphan keys',COUNT_BIG(*) FROM dw.FactPopulation f
LEFT JOIN dw.DimDate d ON f.YearStart=d.CalendarDate
LEFT JOIN dw.DimState s ON f.StateCode=s.StateCode
WHERE d.CalendarDate IS NULL OR s.StateCode IS NULL
UNION ALL SELECT 'disabled or untrusted fact foreign keys',COUNT_BIG(*) FROM sys.foreign_keys
WHERE parent_object_id IN (OBJECT_ID('dw.FactElectricitySales'),OBJECT_ID('dw.FactPopulation'))
AND (is_disabled=1 OR is_not_trusted=1)
UNION ALL SELECT 'fact rows at aggregate sector',COUNT_BIG(*) FROM dw.FactElectricitySales WHERE SectorCode='ALL'
UNION ALL SELECT 'Census national population differences',COUNT_BIG(*)
FROM (SELECT PopulationYear,SUM(Population) AS StateTotal FROM dw.FactPopulation
      WHERE StateCode<>'PR' GROUP BY PopulationYear) f
FULL JOIN (SELECT PopulationYear,Population FROM stg.PopulationAggregate WHERE SummaryLevel='010') a
ON f.PopulationYear=a.PopulationYear
WHERE f.StateTotal IS NULL OR a.Population IS NULL OR f.StateTotal<>a.Population
UNION ALL SELECT 'missing monthly US/ALL or state detail',COUNT_BIG(*)
FROM dw.DimDate d
WHERE DAY(d.CalendarDate)=1 AND d.CalendarDate BETWEEN '20200101' AND
    (SELECT MAX(MonthStart) FROM (SELECT MAX(MonthStart) AS MonthStart FROM stg.ElectricityAggregate
                                  UNION ALL SELECT MAX(MonthStart) FROM dw.FactElectricitySales) ends)
  AND (NOT EXISTS (SELECT 1 FROM stg.ElectricityAggregate a WHERE a.MonthStart=d.CalendarDate
                   AND a.GeographyCode='US' AND a.SectorCode='ALL')
       OR NOT EXISTS (SELECT 1 FROM dw.FactElectricitySales f WHERE f.MonthStart=d.CalendarDate))
UNION ALL SELECT 'electricity aggregates with incorrect scope',COUNT_BIG(*)
FROM stg.ElectricityAggregate a
WHERE a.GeographyLevel <> CASE WHEN a.GeographyCode='US' THEN 'national'
    WHEN EXISTS (SELECT 1 FROM dw.DimState s WHERE s.StateCode=a.GeographyCode) THEN 'state'
    ELSE 'regional' END;
GO
-- Residuals are the sum of reported state-sector values less the independently published U.S. series.
WITH detail AS (
    SELECT MonthStart,SUM(RevenueUSD) AS RevenueUSD,SUM(SalesMWh) AS SalesMWh,
           SUM(Customers) AS Customers,
           COUNT(*)-COUNT(RevenueUSD) AS MissingRevenue,COUNT(*)-COUNT(SalesMWh) AS MissingSales,
           COUNT(*)-COUNT(Customers) AS MissingCustomers,
           SUM(CASE WHEN SalesMWh IS NOT NULL THEN RevenueUSD END) AS MatchedRevenueUSD,
           SUM(CASE WHEN RevenueUSD IS NOT NULL THEN SalesMWh END) AS MatchedSalesMWh
    FROM dw.FactElectricitySales GROUP BY MonthStart
), us_totals AS (
    SELECT * FROM stg.ElectricityAggregate WHERE GeographyCode='US' AND SectorCode='ALL'
)
SELECT COALESCE(d.MonthStart,n.MonthStart) AS MonthStart,
       d.RevenueUSD-n.RevenueUSD AS RevenueDeltaUSD,d.SalesMWh-n.SalesMWh AS SalesDeltaMWh,
       d.Customers-n.Customers AS KnownAccountsDelta,
       CAST(0.1*d.MatchedRevenueUSD/NULLIF(d.MatchedSalesMWh,0)-100*n.PriceUSDPerKWh
            AS decimal(14,6)) AS PriceDeltaCentsPerKWh,
       d.MissingRevenue,d.MissingSales,d.MissingCustomers
FROM detail d FULL JOIN us_totals n ON d.MonthStart=n.MonthStart
ORDER BY MonthStart;
GO
-- Drill into missing source values for the months with the largest national revenue or volume residual.
WITH by_month AS (
    SELECT f.MonthStart,ABS(SUM(f.RevenueUSD)-n.RevenueUSD) AS RevenueGap,
           ABS(SUM(f.SalesMWh)-n.SalesMWh) AS SalesGap
    FROM dw.FactElectricitySales f JOIN stg.ElectricityAggregate n ON n.MonthStart=f.MonthStart
      AND n.GeographyCode='US' AND n.SectorCode='ALL'
    GROUP BY f.MonthStart,n.RevenueUSD,n.SalesMWh
), ranked AS (
    SELECT MonthStart,RANK() OVER(ORDER BY RevenueGap DESC) AS RevenueRank,
           RANK() OVER(ORDER BY SalesGap DESC) AS SalesRank FROM by_month
)
SELECT f.MonthStart,f.StateCode,f.SectorCode,f.RevenueUSD,f.SalesMWh,f.Customers
FROM dw.FactElectricitySales f JOIN ranked r ON r.MonthStart=f.MonthStart
WHERE (r.RevenueRank=1 OR r.SalesRank=1) AND (f.RevenueUSD IS NULL OR f.SalesMWh IS NULL)
ORDER BY f.MonthStart,f.StateCode,f.SectorCode;
