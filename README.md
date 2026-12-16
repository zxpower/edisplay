# edisplay

Local dashboard for the electricity consumption data saved by `hourly.py` of the [AS Sadales tīkls scraper](https://github.com/zxpower/st), with Nord Pool prices of Latvia.

![Dashboard with the consumption and prices of a month](docs/dashboard.png)

- **Dashboard**: consumption, electricity sent to the grid and prices by day, month or year as bars or lines
- **Costs**: monthly comparison of a fixed price and Nord Pool including all fees, and the cheapest grid tariff plan
- **Suppliers**: costs of your consumption with the offers of other suppliers
- **Custom view**: choose the period, grouping and values without writing a query
- **SQL**: run your own queries
- **Settings**: import files, name the meters and enter the prices

The screenshots have invented readings.

## Start

Docker is required. Download the data with the [scraper](https://github.com/zxpower/st) first, by default it is expected in `../st/data`:

```bash
git clone https://github.com/zxpower/edisplay
cd edisplay
```

Then build the container and import the data:

```bash
docker compose up -d --build
docker compose exec edisplay import
```

Open http://localhost:8090. There is no login, so the page is available only on this computer.

To change the directory of the files or the port, create an `.env` file:

```bash
EDISPLAY_FILES=/path/to/data
EDISPLAY_PORT=8091
```

To update, get the latest version and run `docker compose up -d --build` again. The data is kept.

## Import

The directory must have a subdirectory for each meter, e.g. `data/<meter>/2026-11-01.json` or `data/<meter>/2026-11-01-15min.json`. After downloading new data run the `import` command again or use the Import button in Settings, where files can also be uploaded. Readings that are already imported are updated, not duplicated.

Names of the meters are changed in Settings.

To use the NETO data, save it with `neto.py` of the scraper and import it in the same way. The file is `data/<meter>/neto.json`.

## Costs

![Monthly comparison of the costs](docs/costs.png)

Enter the prices of each meter in Settings to compare a fixed price with Nord Pool. The Costs page compares the months and the dashboard shows the total costs of the selected period. Each entry is valid until the next one, so changes of the contract or the grid fees can be added without affecting the earlier costs.

- Prices are entered without VAT, the costs include it.
- The total is the electricity, the monthly fee of the supplier, the balancing capacity fee, the grid fees and VAT.
- The balancing capacity fee ("balansēšanas jaudas uzturēšanas maksa") is charged for each kWh since July 2025 and changes every month. Some suppliers include it in the price, so it can be turned off for each offer. The values until February 2027 are included, the next ones have to be added in Settings.
- Grid fees of Sadales tīkls consist of a price for each kWh and a monthly capacity fee. The values of the Pamata, Speciālais and Jaudīgais plans can be filled in automatically.
- Monthly fees are divided by days and counted only for the days with readings.
- Electricity sent to the grid is not included in the comparison.

### Support for protected users

The state support ("aizsargāto lietotāju atbalsts") is turned on for each meter in the prices in Settings, with the amount for each month. It is given for one contract, so do not turn it on for several meters unless each of them really has it.

- The amounts are 25 € for large families and 20 € for low-income households, people with group I disability and families with a disabled child. If several apply, they are added together. Check them on the page of the [ministry](https://www.kem.gov.lv/lv/atbalsts-elektroenergijas-pateretajiem), because they are not updated automatically.
- It is subtracted from the electricity and grid fees without VAT. VAT is paid for the full amount.
- The unused part is saved for the next months and is deleted at the end of the year. It is also lost when the supplier is changed, but this is not included in the calculation.
- The rules do not mention the monthly fee of the supplier and the balancing capacity fee. It is assumed that they are covered too.
- For the days without readings it is not counted, the same as the monthly fees.
- The comparisons of suppliers and grid tariff plans do not include it.

### NETO accounting

It is turned on when `neto.json` is imported, or for each meter in Settings.

- Electricity sent to the grid is subtracted from the consumption of the same month. If more is sent than consumed, the rest is saved and used in the next months. It is deleted on 1 March.
- The electricity price and the balancing capacity fee are counted only for the consumption that is left to pay for. Grid fees are paid for all of it.
- The data of the portal is used for the finished months. Months that are not in `neto.json` are calculated from the readings.
- It is not known which hours are left to pay for, so it is assumed that they are divided in the same way as the consumption of the month. This affects only Nord Pool prices and prices by the time of day.

### Grid tariff plan

The Costs page also calculates the grid fees of the selected months with the Speciālais, Pamata and Jaudīgais plans and recommends the cheapest one.

- The connection (phases and amperes) is found from the grid fees in Settings, or can be chosen on the page.
- The rates of 2027 are used for all months, because the Jaudīgais plan is available from January 2027.
- Incomplete months are estimated from the average of the available days, months with less than 7 days are skipped.
- Choose at least 12 months, because the consumption changes during the year. The recommendation assumes that it will be similar in the future.

The rates are in `app/grid.py` and have to be changed there when Sadales tīkls changes them. They are from a comparison site and not from Sadales tīkls directly, so check them before changing the plan.

## Suppliers

![Costs with the offers of the suppliers](docs/suppliers.png)

The Suppliers page calculates what the consumption of the selected months would cost with each offer and compares it with the current contract from Settings.

- Offers with a fixed price, the Nord Pool price and prices that depend on the time of day are compared. The last ones use the hour of each reading, weekends and public holidays.
- The costs have the electricity, the monthly fee, the balancing capacity fee and VAT. Grid fees are the same with all suppliers, so they are left out.
- Fixed prices are the current offers, but Nord Pool prices are from the past.
- The included offers are in `app/offers.py`, copied from [energija24.lv](https://www.energija24.lv/) on 16 December 2026. They are not updated automatically. All offers can be changed on the page and new ones can be added. Changes of an included offer are saved in the database and can be undone.
- Terms that could not be confirmed are described in the notes of the offer. Check the offer with the supplier before signing.

## Data

- Times are shown in Latvian time and mark the start of the interval.
- If an hour has both hourly and 15 minute readings, only one of them is counted. 15 minute readings are preferred, unless some of them are missing.
- "Sent to grid" is the electricity returned to the grid, not all the electricity produced.
- Values are expected to be in kWh.
- Finished days without all readings are reported as missing. Readings that the portal has filled with zeros can not be detected.
- Prices are Nord Pool day-ahead prices from the [Elering API](https://dashboard.elering.ee/), without VAT, supplier markup and grid fees. They are retrieved during the import for the days with readings. Only the dates are sent to Elering. Before 1 October 2025 the prices were hourly.

The SQL page accepts only `SELECT` queries. Use the `data` view, which is described on the page.

## Storage

The SQLite database is stored in a Docker volume and is kept when the container is rebuilt. `docker compose down -v` deletes it, including the names of the meters. To make a copy:

```bash
docker compose cp edisplay:/data/edisplay.db .
```

## Tests

```bash
python3 -m venv venv
source venv/bin/activate
pip3 install -r requirements-dev.txt
python3 -m pytest
```

## License

[MIT](LICENSE). The included [Apache ECharts](https://echarts.apache.org/) has the Apache License 2.0.
