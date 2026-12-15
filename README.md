# edisplay

Local dashboard for the electricity consumption data saved by `hourly.py` of the [AS Sadales tīkls scraper](https://github.com/zxpower/st), with Nord Pool prices of Latvia.

## Start

Docker is required.

```bash
docker compose up -d --build
docker compose exec edisplay import
```

Open http://localhost:8090. There is no login, so the page is available only on this computer.

By default the files are read from `../st/data`. To change the directory or the port, create an `.env` file:

```bash
EDISPLAY_FILES=/path/to/data
EDISPLAY_PORT=8091
```

## Import

The directory must have a subdirectory for each meter, e.g. `data/<meter>/2026-11-01.json` or `data/<meter>/2026-11-01-15min.json`. After downloading new data run the `import` command again or use the Import button in Settings, where files can also be uploaded. Readings that are already imported are updated, not duplicated.

Names of the meters are changed in Settings.

## Data

- Times are shown in Latvian time and mark the start of the interval.
- If an hour has both hourly and 15 minute readings, only one of them is counted. 15 minute readings are preferred, unless some of them are missing.
- "Sent to grid" is the electricity returned to the grid, not all the electricity produced.
- Values are expected to be in kWh.
- Finished days without all readings are reported as missing. Readings that the portal has filled with zeros can not be detected.
- Prices are Nord Pool day-ahead prices from the [Elering API](https://dashboard.elering.ee/), without VAT, supplier markup and grid fees, so the costs do not match the bill. They are retrieved during the import for the days with readings. Only the dates are sent to Elering. Before 1 October 2025 the prices were hourly.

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
