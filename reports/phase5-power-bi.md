# Fase 5 · Construcción del reporte en Power BI Desktop

Abre el [informe terminado en Power BI Desktop](../powerbi/Energy%20Market%20Intelligence.pbix). La portada **Introducción** explica qué pregunta responde cada página. Usa los botones para navegar (Ctrl + clic en el modo de edición de Desktop) o elige una pestaña inferior.

**Executive Overview** muestra inicialmente el acumulado nacional de enero a septiembre de 2026. **Regional Market Analysis** abre en 2025, el último año con ventas completas y población publicada en este corte. En **Customer & Pricing Analysis**, selecciona **Mes → 9** para reproducir las cuotas de septiembre de 2026.

El archivo contiene los datos importados y las 16 medidas. Para incorporar una nueva carga de `EnergyMarketDW`, usa **Inicio → Actualizar**. Los pasos siguientes permiten reconstruir el informe y comprobar los resultados.

## 1. Qué historia cuentan los datos

Hallazgos obtenidos en SQL Server para el corte de septiembre de 2026. Las cifras nacionales proceden de las series publicadas por la EIA. Los datos por habitante combinan las ventas estatales de la EIA con la población del Census Bureau. [Consultas de KPI](../sql/04_kpis.sql)

| Página | Hallazgo que puedes presentar | Qué mostrar |
| --- | --- | --- |
| Executive Overview | Entre enero y septiembre de 2026, los ingresos crecieron un 8,65 % frente a los mismos meses de 2025. La energía vendida creció un 2,39 %. El precio implícito nacional pasó de 13,57 a 14,40 ¢/kWh. | Coloca ambos crecimientos juntos. El precio ponderado ayuda a explicar la diferencia y también refleja cambios en la composición de las ventas. |
| Regional Market Analysis | En 2025 Texas lideró por volumen con 533,26 millones de MWh. North Dakota lideró por intensidad con 37,88 MWh por habitante, frente a 16,82 en Texas. | Muestra los dos rankings lado a lado. El indicador por habitante incluye usos comerciales e industriales. |
| Customer & Pricing Analysis | En septiembre de 2026 el sector residencial aportó el 47,45 % de los ingresos nacionales y el comercial, el 36,83 %. El precio residencial fue 18,17 ¢/kWh y el industrial, 9,52 ¢/kWh. | Usa el mismo mes para contrastar participación y precio. |

## 2. Conectar e importar

1. Abre un informe en blanco en Power BI Desktop. Elige **Inicio → Obtener datos → SQL Server**.
2. Escribe **localhost** como servidor y **EnergyMarketDW** como base de datos. Selecciona **Importar → Aceptar → Windows → Usar mis credenciales actuales → Conectar**. Si aparece el error «cadena de certificados no es de confianza» con esta instancia local, agrega `localhost` a la variable de entorno de usuario `PBI_SQL_TRUSTED_SERVERS` en Windows, reinicia Desktop y repite la conexión. [Conector SQL Server de Microsoft](https://learn.microsoft.com/es-es/power-query/connectors/sql-server)
3. En el navegador activa **Seleccionar varios elementos**, marca los seis objetos de la tabla siguiente y pulsa **Transformar datos**. Las dos vistas nacionales ya están instaladas en esta base. Para reproducirlas en otra copia del warehouse, ejecuta [el script de vistas](../sql/05_powerbi_views.sql) dentro de `EnergyMarketDW`.
4. En Power Query, cambia el nombre de cada consulta al **nombre en el modelo** de la tabla, respetando la escritura. DAX usa estos nombres. Comprueba los tipos y pulsa **Cerrar y aplicar**.

| Objeto SQL | Nombre en el modelo | Contenido y tipos que debes verificar |
| --- | --- | --- |
| dw.DimDate | DimDate | Calendario diario. CalendarDate de tipo Fecha, CalendarYear y MonthNumber enteros, YearMonth texto con formato AAAA-MM. |
| dw.DimState | DimState | Estado, región y división del Census. StateCode y StateFIPS de tipo Texto. |
| dw.DimSector | DimSector | SectorCode y SectorName de tipo Texto. |
| rpt.USMonthlyMarket | USMonthlyMarket | Un total nacional por mes. MonthStart de tipo Fecha, Customers entero, RevenueUSD y SalesMWh decimales. |
| rpt.USMonthlySector | USMonthlySector | Una fila por mes y sector nacional individual. Mismos tipos que la vista anterior y SectorCode de tipo Texto. |
| rpt.StateAnnualConsumptionPerCapita | StateAnnualConsumptionPerCapita | Una fila por estado y año con doce ventas mensuales y población positiva coincidente. CalendarYear y Population enteros, SalesMWh decimal y StateCode texto. |

Este modelo usa los totales publicados para las tarjetas nacionales. Sumar el detalle estatal disponible puede producir diferencias, por ejemplo cuando falta volumen de un sector. La vista anual ya ha emparejado ventas y población a la granularidad correcta.

## 3. Configurar el modelo

1. En **Archivo → Opciones y configuración → Opciones → Archivo actual → Carga de datos**, desactiva **Fecha y hora automáticas**. En la vista **Modelo**, selecciona `DimDate` y elige **Herramientas de tabla → Marcar como tabla de fechas → CalendarDate**. El calendario existente contiene todos los días de los años cubiertos. [Tabla de fechas en Desktop](https://learn.microsoft.com/es-mx/power-bi/transform-model/desktop-date-tables)
2. En **Administrar relaciones**, deja exactamente las cuatro relaciones de abajo. Crea o edita cada una con cardinalidad **uno a varios (1:*)**, filtro cruzado **Único**, desde la dimensión hacia la tabla de valores, y **Activa**. Desktop puede sugerir 1:1 para el total nacional porque hoy hay una sola fila por mes. Selecciona 1:* también en ese caso.

| Lado 1 | Lado * |
| --- | --- |
| DimDate[CalendarDate] | USMonthlyMarket[MonthStart] |
| DimDate[CalendarDate] | USMonthlySector[MonthStart] |
| DimSector[SectorCode] | USMonthlySector[SectorCode] |
| DimState[StateCode] | StateAnnualConsumptionPerCapita[StateCode] |

3. El segmentador regional usará el año de la propia vista anual. Así ofrece únicamente los años disponibles y el indicador conserva su significado al cambiar los filtros mensuales de las otras páginas. El segmentador de sector alcanza solamente la serie sectorial, por lo que el denominador de cuota conserva el total de EE. UU.
4. Selecciona `DimDate[CalendarYear]`, `DimDate[MonthNumber]` y `StateAnnualConsumptionPerCapita[CalendarYear]` y establece **Resumen predeterminado → No resumir**. Usa `DimDate[YearMonth]` directamente en los ejes y ordénalo de forma ascendente. Su formato de texto ya respeta el orden cronológico.

## 4. Cargar y comprobar las 16 medidas

1. Abre **Vista de consultas DAX → Nueva consulta**. Copia todo [medidas.dax](../powerbi/medidas.dax), desde `DEFINE` hasta el último `ORDER BY`. Pégalo y pulsa **Ejecutar**. El archivo usa el separador DAX estándar de coma. Si tu Desktop usa separadores localizados, desactiva esa opción en **Archivo → Opciones y configuración → Opciones → Configuración regional**.
2. Comprueba los tres resultados con la tabla de abajo. Pulsa **Actualizar modelo con los cambios** para guardar las medidas de las tres tablas y vuelve a la vista Informe. [Vista de consultas DAX](https://learn.microsoft.com/es-es/power-bi/transform-model/dax-query-view)
3. En **Herramientas de medida → Formato**, aplica **Porcentaje, 2 decimales** a crecimiento y cuota, **Número decimal, 2 decimales** a precios, USD por cuenta y MWh por habitante, y **Número entero con separador de miles** a cuentas y población. Para energía usa MWh y para ingresos, USD. En las tarjetas de importes grandes puedes usar unidades automáticas con dos decimales. Conserva las unidades monetarias en el título.
4. En la vista Modelo oculta las columnas numéricas de origen de las tres tablas de valores, incluida `MWhPerCapita`. Mantén visible el año de la vista anual y todas las medidas. Así un arrastre al lienzo utiliza la medida que calcula el total correcto.

| Comprobación | Resultado esperado con el corte validado |
| --- | --- |
| Nacional, enero–septiembre de 2026 | USD 459.218.321.360 de ingresos, 3.189.191.158,97 MWh, 166.017.155,44 cuentas mensuales promedio, 14,3992 ¢/kWh y USD 2.766,09 por cuenta durante los nueve meses. Crecimientos de ingresos y energía de 8,648 % y 2,387 %. |
| Sector, septiembre de 2026 | Residential 47,451 %, Commercial 36,828 %, Industrial 15,563 %, Transportation 0,157 %. |
| Cinco primeras jurisdicciones por MWh/habitante, 2025 | North Dakota 37,88 · Wyoming 29,41 · Louisiana 21,07 · West Virginia 19,07 · Nebraska 18,61. |

**Cómo leer las medidas.** Las cuentas mensuales son el promedio de los saldos de cada mes observado. El ingreso por cuenta divide los ingresos de todo el período entre ese promedio y cambia con la duración seleccionada. El precio en ¢/kWh equivale a 0,1 × ingresos en USD / ventas en MWh. En la serie sectorial entran al cálculo del precio las filas con ambos valores. La cuota usa los ingresos del sector seleccionado divididos por los ingresos publicados de todo el país en los mismos meses.

El crecimiento toma los meses observados en la selección y busca esos mismos meses doce meses antes. El primer año y las comparaciones sin base completa quedan en blanco. Los MWh por habitante dividen la suma de ventas de las jurisdicciones elegibles entre su población conjunta para un solo año. Un filtro con varios años devuelve vacío.

## 5. Construir las páginas

Crea tres páginas con los nombres de los encabezados siguientes. Elige **Formato de página → Configuración del lienzo → 16:9**. Usa márgenes de unos 24 px, fondo `#F4F6F8`, tarjetas blancas, texto `#17324D` y fuente Segoe UI. Reserva la franja superior para el título y los filtros, la siguiente para tarjetas y el resto para gráficos. Usa azul `#245B91` para ingresos, verde azulado `#087E83` para energía y ámbar oscuro `#A85D00` para precios. Escribe las unidades en los títulos de los ejes.

En las tablas siguientes, los nombres entre corchetes identifican **medidas**. Para el tooltip de un gráfico, arrastra los campos indicados al contenedor **Información sobre herramientas** de ese visual. En **Ver → Sincronizar segmentaciones**, deja los segmentadores locales a cada página.

### Executive Overview

En la cabecera añade dos segmentadores desplegables. Para **Año**, usa `DimDate[CalendarYear]` con selección única y selecciona **2026**. Para **Mes**, usa `DimDate[MonthNumber]` con selección múltiple y todos los meses. En los **filtros de este objeto visual** del segmentador Mes, añade `[Ingresos EE.UU. USD]` y selecciona **no está en blanco**. En el corte inicial, el año 2026 muestra enero a septiembre.

| Posición y visual | Campos que debes arrastrar | Configuración |
| --- | --- | --- |
| Fila superior · cuatro tarjetas | Un valor por tarjeta. `[Ingresos EE.UU. USD]`, `[Energía EE.UU. MWh]`, `[Crecimiento ingresos EE.UU. %]`, `[Crecimiento energía EE.UU. %]` | Títulos **Ingresos (USD)**, **Energía vendida (MWh)**, **Ingresos interanuales** y **Energía interanual**. |
| Izquierda · columnas agrupadas | Eje X `DimDate[YearMonth]`, eje Y `[Ingresos EE.UU. USD]`. Tooltip `[Crecimiento ingresos EE.UU. %]` y `[Energía EE.UU. MWh]`. | **Ingresos mensuales (USD)**. Ordena por YearMonth ascendente. |
| Derecha · líneas | Eje X `DimDate[YearMonth]`, eje Y `[Precio EE.UU. ¢ por kWh]`. Tooltip `[Cuentas mensuales EE.UU.]` y `[Ingresos EE.UU. por cuenta USD]`. | **Precio nacional ponderado (¢/kWh)**. Activa marcadores y muestra dos decimales. |

En **Formato → Editar interacciones**, selecciona cada segmentador y marca **Filtrar** en las tarjetas y ambos gráficos. Desde las columnas y desde la línea, marca **Ninguno** sobre las tarjetas y sobre el otro gráfico. Las tarjetas conservarán el período elegido mientras inspeccionas un mes. [Interacciones entre visuales](https://learn.microsoft.com/es-es/power-bi/create-reports/service-reports-visual-interactions)

### Regional Market Analysis

Añade dos segmentadores. Usa `StateAnnualConsumptionPerCapita[CalendarYear]` con selección única, inicialmente **2025**, y `DimState[RegionName]` con selección múltiple, inicialmente todas. En el filtro del segmentador de región excluye el valor vacío. El corte de 2025 cubre los 50 estados y el Distrito de Columbia.

| Posición y visual | Campos que debes arrastrar | Configuración |
| --- | --- | --- |
| Fila superior · tres tarjetas | `[Energía anual MWh]`, `[Población cubierta]`, `[MWh por habitante]` | Títulos **Ventas anuales (MWh)**, **Residentes cubiertos** y **MWh por habitante**. |
| Izquierda · barras agrupadas | Eje Y `DimState[StateName]`, eje X `[Energía anual MWh]`. Tooltip `[MWh por habitante]`. | **Diez mercados por volumen vendido**. En filtros del visual, StateName → Top N → Superior 10 → Por valor `[Energía anual MWh]` → Aplicar filtro. Orden descendente por energía. |
| Derecha · barras agrupadas | Eje Y `DimState[StateName]`, eje X `[MWh por habitante]`. Tooltip `[Energía anual MWh]` y `[Población cubierta]`. | **Diez mercados por MWh por habitante**. Aplica Top N 10 por `[MWh por habitante]` y ordena por esa medida, descendente. |

Configura ambos segmentadores para **Filtrar** todos los visuales. Configura **Ninguno** desde cada ranking hacia el otro y hacia las tarjetas. Al elegir una región se recalculan ambos rankings y las tres tarjetas. Con todas las regiones, 2025 debe dar **341.784.857 residentes**.

### Customer & Pricing Analysis

Añade segmentadores de **Año** (`DimDate[CalendarYear]`, selección única, **2026**), **Mes** (`DimDate[MonthNumber]`, múltiple, todos los disponibles) y **Sector** (`DimSector[SectorName]`, múltiple, todos). Aplica al segmentador Mes el mismo filtro de ingresos nacionales de la primera página. Selecciona el mes **9** para reproducir la comparación residencial e industrial.

| Posición y visual | Campos que debes arrastrar | Configuración |
| --- | --- | --- |
| Fila superior · tres tarjetas | `[Cuentas mensuales sector]`, `[Precio sector ¢ por kWh]`, `[Ingresos sector por cuenta USD]` | Títulos **Cuentas mensuales promedio**, **Precio ponderado (¢/kWh)** e **Ingresos del período por cuenta (USD)**. |
| Izquierda · líneas | Eje X `DimDate[YearMonth]`, eje Y `[Precio sector ¢ por kWh]`, leyenda `DimSector[SectorName]`. Tooltip `[Energía sector MWh]`. | **Precio mensual por sector (¢/kWh)**. Orden cronológico y marcadores. Elige todos los meses para ver la evolución. |
| Derecha · matriz | Filas `DimSector[SectorName]`. Valores `[Ingresos sector USD]`, `[Cuota ingresos EE.UU. %]`, `[Precio sector ¢ por kWh]`. | **Participación y precio por sector**. Ordena por cuota descendente. Mantén el total general para ver la cuota conjunta de los sectores seleccionados. |

Configura los tres segmentadores para **Filtrar** todos los visuales. Desde la matriz, activa **Filtrar** en la línea y las tarjetas. Desde la línea, selecciona **Ninguno** en las tarjetas y la matriz. Para comprobar el denominador selecciona septiembre de 2026 y Residential en el segmentador de sector. La cuota debe mantenerse en **47,45 %**.

## 6. Formato condicional y revisión final

1. En cada tarjeta de crecimiento abre **Formato visual → Valor destacado → Color → fx → Reglas**. Usa la propia medida y el tipo **Número**. Del mínimo a menos de 0 usa `#A33C32`. Desde 0 hasta el máximo usa `#176B54`. Mantén el signo y el valor porcentual visibles.
2. En la matriz selecciona **Formato visual → Elementos de celda**, elige la serie **Cuota ingresos EE.UU. %** y activa **Barras de datos**. Fija el mínimo en **Número 0**, el máximo en **Número 1** y usa `#A9CDE4`. Muestra también el porcentaje. Con el mismo máximo, una cuota conserva su escala aunque elijas un único sector.
3. Pasa el cursor sobre una barra estatal y un punto de precio para revisar los tooltips. En la primera página cambia a 2020 y comprueba que el crecimiento quede vacío. Vuelve a 2026 y comprueba que las tarjetas coinciden con la sección 4. En la segunda página comprueba que el año más reciente disponible es 2025.
4. Guarda como **Energy Market Intelligence.pbix**. Después de una nueva carga del warehouse, usa **Inicio → Actualizar** y revisa los años y meses guardados en los segmentadores antes de presentar.
