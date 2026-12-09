# Energy Market Intelligence

¿Por qué crecieron más los ingresos que la cantidad de electricidad vendida en Estados Unidos? Este informe de Power BI explora la relación entre ingresos, volumen y precio en el mercado minorista, y permite comparar estados y sectores de clientes. Combina las ventas mensuales de la Administración de Información Energética de EE. UU. (EIA) con las estimaciones anuales de población de la Oficina del Censo de EE. UU.

**Para explorar el informe**, abre el archivo en Power BI Desktop y empieza por la pestaña *Introducción*. Los datos ya están cargados. Solo necesitas SQL Server si quieres actualizarlos. [Descargar el informe de Power BI (.pbix)](powerbi/Energy%20Market%20Intelligence.pbix?raw=true)

| Pregunta de negocio | Hallazgo | Página del informe |
| --- | --- | --- |
| ¿Qué explica el crecimiento de los ingresos nacionales? | Entre enero y septiembre de 2026, los ingresos crecieron un **8,65 %** frente a los mismos meses de 2025 y la energía vendida, un **2,39 %**. El precio ponderado por volumen pasó de **13,57 a 14,40 centavos de dólar por kWh**. | Executive Overview |
| ¿Qué estados lideran en ventas totales y en ventas por habitante? | En 2025, **Texas** lideró por volumen con **533,26 millones de MWh**. **Dakota del Norte** encabezó las ventas por habitante con **37,88 MWh**. Esta cifra incluye la electricidad destinada a comercios e industrias. | Regional Market Analysis |
| ¿Qué proporción de los ingresos proviene del sector residencial? | En septiembre de 2026, el sector residencial aportó el **47,45 %** de los ingresos nacionales. Su precio ponderado fue de **18,17 centavos de dólar por kWh**, frente a **9,52** en el sector industrial. | Customer & Pricing Analysis |

Los períodos, las medidas y las comprobaciones de estas cifras están documentados en los [resultados de validación en SQL](reports/phase4-validation.md) y en la [guía del informe](reports/phase5-power-bi.md).

Construí la primera versión del informe en Power BI y quise que, desde la portada, cada lector pudiera elegir qué pregunta explorar. Usé Codex como apoyo para implementar la extracción, la transformación y la carga en Python y SQL, comprobar los indicadores y afinar el informe final.

## Ejecución en Windows

Desde la carpeta raíz del proyecto, instala las dependencias de Python y configura `EIA_API_KEY` en un archivo local `.env`. Puedes usar `.env.example` como plantilla. La clave pública de demostración tiene una cuota reducida y compartida. [Registro para obtener una clave de la EIA](https://www.eia.gov/opendata/register.php)

```powershell
python -m pip install -r requirements.txt
python scripts/extract.py
```

Usa `--source census` o `--source eia` para actualizar una sola fuente. Cada descarga completa se guarda en `data/raw/<source>/<UTC run ID>/`. Su manifiesto registra las direcciones de origen, las horas de descarga, los tamaños de los archivos, las huellas SHA-256 y la cantidad de filas. Los registros de ejecución se guardan en `logs/`.

Si la descarga de la EIA se interrumpe por un problema de red o de cuota, el extractor conserva las páginas verificadas y la fecha de corte original en una carpeta con el sufijo `.partial`. Para reanudarla, pasa el identificador de esa ejecución sin el sufijo. Si la API devuelve una clave privada entre los metadatos de la solicitud, el extractor la oculta antes de archivar la respuesta y conserva los datos observados.

```powershell
python scripts/extract.py --source eia --resume-eia <UTC-run-ID>
```

## Fuentes y cobertura

El extractor de la EIA solicita datos mensuales desde enero de 2020 hasta el último período disponible en la API de ventas minoristas. Comprueba las unidades con los metadatos de la API, concilia las filas descargadas con el total declarado y verifica la cobertura mensual y la unicidad de cada combinación de mes, zona geográfica y sector. Las respuestas originales conservan los totales geográficos y sectoriales y los valores nulos para la etapa de transformación. [Documentación de la API de la EIA](https://www.eia.gov/opendata/documentation.php)

| Campo de la EIA | Unidad de origen |
| --- | --- |
| `revenue` | Millones de dólares estadounidenses |
| `sales` | Millones de kilovatios hora |
| `customers` | Número de clientes |
| `price` | Centavos de dólar estadounidense por kWh |

El extractor del censo busca el archivo CSV compatible más reciente de la serie `NST-EST*-ALLDATA`, a partir de la edición de 2025. Verifica que incluya columnas anuales de población desde 2020. Archiva el CSV con todos sus niveles geográficos y guarda junto a él el catálogo HTML del que se obtuvo. [Estimaciones de población de la Oficina del Censo](https://www.census.gov/data/datasets/time-series/demo/popest/2020s-state-total.html)

## Transformación de los datos

Ejecuta `python scripts/transform.py` con Python 3.11 o posterior. El script selecciona las descargas completas más recientes del censo y de la API de ventas minoristas, y verifica sus huellas digitales. Si falta la descarga de la API, también puede leer el archivo oficial de descarga masiva de la EIA. Para descargarlo y seleccionarlo de forma explícita, ejecuta estos comandos. [Archivos de descarga masiva de la EIA](https://www.eia.gov/opendata/bulkfiles.php)

```powershell
python scripts/extract.py --source eia_bulk
python scripts/transform.py --electricity eia_bulk
```

Cada ejecución completa genera cuatro archivos CSV, un informe de calidad y un manifiesto en `data/processed/<UTC run ID>/`. El manifiesto registra las rutas de origen, las filas de cada CSV y sus huellas SHA-256. El proceso de carga verifica esos datos antes de confirmar la actualización. El validador de la fase 4 también permite conciliar ejecuciones antiguas que carecen de manifiesto de transformación.

Al importar los archivos, lee los códigos FIPS como texto de dos caracteres para conservar los ceros iniciales. El archivo `data/reference/state.txt` relaciona cada código FIPS con la abreviatura postal del estado. [Códigos estatales de la Oficina del Censo](https://www2.census.gov/geo/docs/reference/state.txt)

| Archivo | Qué representa y cómo se utiliza |
| --- | --- |
| `electricity.csv` | Una fila por mes, estado o Distrito de Columbia y sector individual con datos observados. Contiene ingresos en USD, ventas en MWh, cuentas de clientes del mes y precio publicado en USD/kWh. |
| `electricity_aggregates.csv` | Series mensuales nacionales y regionales, más los totales estatales de todos los sectores. Selecciona un solo nivel geográfico y un solo alcance sectorial para evitar el doble conteo. |
| `population.csv` | Una estimación anual publicada por jurisdicción, incluido Puerto Rico. Para calcular indicadores por habitante, usa la población del mismo estado y año que las ventas. |
| `population_aggregates.csv` | Totales anuales publicados para Estados Unidos y para las regiones y divisiones del censo. |
| `quality.md` | Manifiestos de entrada, cobertura, comprobaciones de claves, valores nulos, ceros, valores negativos y conciliación de población. |

Al procesar la descarga masiva, el script combina las cuatro series por las claves observadas. La disponibilidad varía según el estado, el sector y la medida. Los valores ausentes quedan en blanco. Si ninguna serie contiene datos de un estado y sector para un mes, esa combinación se omite.

## Almacén de datos en SQL Server

Ejecuta el script de carga desde la raíz del proyecto para crear o actualizar `EnergyMarketDW` en la instancia local predeterminada de SQL Server. Usa autenticación de Windows y el controlador Microsoft ODBC Driver 18 o 17. La cuenta de Windows necesita permiso para crear la base de datos la primera vez. La conexión local está cifrada y confía en el certificado de la instancia.

```powershell
python scripts/load_dw.py
```

Usa `--server` para indicar una instancia local con nombre o `--snapshot` para elegir una ejecución de transformación concreta. El script permite una sola carga a la vez. Primero carga los cuatro archivos en las tablas de preparación y después actualiza las dimensiones y las tablas de hechos. Confirma los datos y los conteos de auditoría en la misma transacción. Si la carga falla, revierte la transacción y registra el error en `audit.LoadRun`.

| Objeto | Granularidad y claves |
| --- | --- |
| `dw.DimDate` | Una fila por día para cada año natural cubierto. |
| `dw.DimState` | Una fila por jurisdicción del censo, con abreviatura postal, código FIPS, región y división. |
| `dw.DimSector` | Una fila por sector individual observado. |
| `dw.FactElectricitySales` | Una fila por mes, estado y sector. La clave combina `MonthStart`, `StateCode` y `SectorCode`. El primer día del mes identifica el período. |
| `dw.FactPopulation` | Una fila por año y estado, identificada por `YearStart` y `StateCode`. El 1 de enero vincula la estimación anual con el calendario. |
| `rpt.MonthlyStateMarket` | Una fila por estado y mes. Los ingresos y las ventas suman los valores disponibles. El precio ponderado utiliza las filas que tienen tanto ingresos como volumen. El total mensual de cuentas queda en blanco si algún sector informado carece de ese dato. |
| `rpt.StateAnnualConsumptionPerCapita` | MWh anuales por habitante a partir de los totales estatales publicados para todos los sectores. Requiere doce valores mensuales de ventas y una estimación de población positiva para el mismo estado y año. |

El esquema `stg` conserva los totales geográficos y sectoriales originales para la conciliación. Ambas tablas de hechos comparten las dimensiones de calendario y estado. La tabla de ventas de electricidad también se relaciona con la dimensión de sector.

## Validación del almacén de datos

Para reproducir la validación con la descarga masiva oficial, actualiza las dos fuentes y transforma los datos. En el último comando, sustituye `<UTC-snapshot-ID>` por el nombre de la carpeta que muestra el script de transformación.

```powershell
python scripts/extract.py --source census
python scripts/extract.py --source eia_bulk
python scripts/transform.py --electricity eia_bulk
python scripts/validate_dw.py --snapshot <UTC-snapshot-ID>
```

El validador mantiene un único bloqueo durante dos cargas consecutivas. Antes de confirmar cada carga, concilia los datos con las observaciones originales, incluidos los valores nulos, las conversiones decimales de unidades y las filas agregadas. La segunda carga debe reproducir las huellas SHA-256 de las nueve tablas de preparación y del almacén. Si ambas cargas pasan las comprobaciones, se genera un informe con los dos identificadores de auditoría, las pruebas de integridad, la conciliación nacional por mes y los indicadores. [Informe de validación](reports/phase4-validation.md)

Para revisar las cifras en SQL Server Management Studio (SSMS), selecciona `EnergyMarketDW`. Los indicadores nacionales usan los totales publicados para todo el país, incluso cuando falta algún dato estatal o sectorial. El crecimiento interanual compara los mismos meses de ambos años. Los indicadores anuales por habitante requieren datos de población del mismo año. [Consultas de integridad y conciliación](sql/03_validate.sql) · [Consultas de indicadores](sql/04_kpis.sql)

## Informe de Power BI y medidas DAX

El informe permite explorar las tendencias nacionales, comparar estados y analizar precios por sector. Esta edición contiene ventas hasta septiembre de 2026 y estimaciones anuales de población hasta 2025. [Abrir el informe de Power BI Desktop](powerbi/Energy%20Market%20Intelligence.pbix)

La guía de construcción documenta los seis objetos importados, sus relaciones, los filtros y las visualizaciones. Para comprobar las cifras, ejecuta las consultas de verificación en la vista de consultas DAX de Power BI Desktop. El script de carga instala automáticamente las vistas SQL de los indicadores nacionales. [Guía de construcción](reports/phase5-power-bi.md) · [Medidas y consultas DAX](powerbi/medidas.dax) · [Vistas SQL nacionales](sql/05_powerbi_views.sql)
