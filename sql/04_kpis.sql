-- Execute in EnergyMarketDW. Use published U.S. all-sector totals for national KPIs.
-- National YTD and previous YTD use the same calendar months.
WITH us_totals AS (
    SELECT *,MAX(MonthStart) OVER () AS LatestMonth FROM stg.ElectricityAggregate
    WHERE GeographyCode='US' AND SectorCode='ALL'
), periods AS (
    SELECT YEAR(MonthStart) AS CalendarYear, MAX(MONTH(LatestMonth)) AS ThroughMonth,
           CASE WHEN COUNT(RevenueUSD)=MAX(MONTH(LatestMonth)) THEN SUM(RevenueUSD) END AS RevenueUSD,
           CASE WHEN COUNT(SalesMWh)=MAX(MONTH(LatestMonth)) THEN SUM(SalesMWh) END AS SalesMWh,
           CASE WHEN COUNT(Customers)=MAX(MONTH(LatestMonth))
                THEN AVG(CAST(Customers AS decimal(20,2))) END AS AvgMonthlyCustomerAccounts
    FROM us_totals
    WHERE YEAR(MonthStart)>=YEAR(LatestMonth)-1 AND MONTH(MonthStart)<=MONTH(LatestMonth)
    GROUP BY YEAR(MonthStart)
)
SELECT *, CAST(0.1*RevenueUSD/NULLIF(SalesMWh,0) AS decimal(12,4)) AS WeightedPriceCentsPerKWh,
       CAST(RevenueUSD/NULLIF(AvgMonthlyCustomerAccounts,0) AS decimal(16,2)) AS YTDRevenuePerAvgAccountUSD,
       CAST(100.0*(RevenueUSD-LAG(RevenueUSD) OVER (ORDER BY CalendarYear)) /
            NULLIF(LAG(RevenueUSD) OVER (ORDER BY CalendarYear),0) AS decimal(10,3)) AS RevenueYoYPct,
       CAST(100.0*(SalesMWh-LAG(SalesMWh) OVER (ORDER BY CalendarYear)) /
            NULLIF(LAG(SalesMWh) OVER (ORDER BY CalendarYear),0) AS decimal(10,3)) AS SalesYoYPct
FROM periods ORDER BY CalendarYear;
GO
-- Sector share of published national revenue for the most recent month.
SELECT a.MonthStart,a.SectorCode,a.RevenueUSD,
       CAST(100.0*a.RevenueUSD/NULLIF(n.RevenueUSD,0) AS decimal(10,3)) AS USRevenueSharePct
FROM stg.ElectricityAggregate a JOIN stg.ElectricityAggregate n
    ON n.GeographyCode='US' AND n.SectorCode='ALL' AND a.MonthStart=n.MonthStart
WHERE a.GeographyCode='US' AND a.SectorCode<>'ALL'
  AND a.MonthStart=(SELECT MAX(MonthStart) FROM stg.ElectricityAggregate WHERE GeographyCode='US' AND SectorCode='ALL')
ORDER BY USRevenueSharePct DESC;
GO
-- Latest eligible full year. Electricity sales are aggregated before joining annual population.
SELECT TOP (5) r.CalendarYear,s.StateName,r.SalesMWh,r.Population,r.MWhPerCapita
FROM rpt.StateAnnualConsumptionPerCapita r JOIN dw.DimState s ON r.StateCode=s.StateCode
WHERE r.CalendarYear=(SELECT MAX(CalendarYear) FROM rpt.StateAnnualConsumptionPerCapita)
ORDER BY r.MWhPerCapita DESC,s.StateName;
