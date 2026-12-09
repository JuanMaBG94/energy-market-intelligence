-- Run in EnergyMarketDW. These views follow the latest committed warehouse load.
CREATE OR ALTER VIEW rpt.USMonthlyMarket AS
SELECT MonthStart, RevenueUSD, SalesMWh, Customers
FROM stg.ElectricityAggregate
WHERE GeographyCode = 'US' AND GeographyLevel = 'national' AND SectorCode = 'ALL';
GO
CREATE OR ALTER VIEW rpt.USMonthlySector AS
SELECT MonthStart, SectorCode, RevenueUSD, SalesMWh, Customers
FROM stg.ElectricityAggregate
WHERE GeographyCode = 'US' AND GeographyLevel = 'national' AND SectorCode <> 'ALL';
GO
