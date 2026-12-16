"""
Web application
"""

import pathlib
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Path, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import costs, db, grid, importer, neto, offers, prices, queries

STATIC = pathlib.Path(__file__).parent.parent / 'static'


@asynccontextmanager
async def lifespan(_app):
    """Prepare the database."""
    db.init()
    yield


app = FastAPI(title='edisplay', lifespan=lifespan)

# There is no login, so do not let other websites opened in the browser use the application
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost', '127.0.0.1'])


@app.middleware('http')
async def protect(request: Request, call_next):
    """Reject changes requested by other websites and set the security headers."""
    origin = request.headers.get('origin')
    if request.method not in ('GET', 'HEAD') and origin is not None \
            and urlsplit(origin).netloc != request.headers.get('host'):
        return JSONResponse({'detail': 'Request from another website'}, status_code=403)

    response = await call_next(request)
    if not request.url.path.startswith(('/docs', '/redoc')):
        response.headers['Content-Security-Policy'] = \
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; " \
            "frame-ancestors 'none'"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Cache-Control'] = 'no-cache'
    return response


@app.exception_handler(queries.QueryError)
@app.exception_handler(importer.ImportFileError)
async def handle_error(_request, error):
    """Show the message of the error."""
    return JSONResponse({'detail': str(error)}, status_code=400)


class MeterName(BaseModel):
    """Name of a meter, empty to show its number"""
    name: str = Field(max_length=100)
    neto: bool | None = None


class Tariff(BaseModel):
    """Prices in ct/kWh and fees in EUR per month without VAT"""
    contract: Literal['fixed', 'dynamic']
    fixed_price: float | None = Field(None, ge=0, le=1000, allow_inf_nan=False)
    fixed_fee: float = Field(0, ge=0, le=10000, allow_inf_nan=False)
    markup: float = Field(0, ge=-100, le=1000, allow_inf_nan=False)
    dynamic_fee: float = Field(0, ge=0, le=10000, allow_inf_nan=False)
    grid_price: float = Field(0, ge=0, le=1000, allow_inf_nan=False)
    grid_fee: float = Field(0, ge=0, le=10000, allow_inf_nan=False)
    vat: float = Field(21, ge=0, le=100, allow_inf_nan=False)
    fixed_balancing: bool = True
    dynamic_balancing: bool = True
    support: float = Field(0, ge=0, le=1000, allow_inf_nan=False)

    @model_validator(mode='after')
    def check_price(self):
        """A fixed price contract must have a price."""
        if self.contract == 'fixed' and self.fixed_price is None:
            raise ValueError('The fixed price is not set')
        return self


class Balancing(BaseModel):
    """Balancing capacity fee of a month, ct/kWh without VAT"""
    price: float = Field(ge=-100, le=100, allow_inf_nan=False)


class Period(BaseModel):
    """Hours with another price, the last hour is not included"""
    days: Literal['all', 'work', 'free']
    hours: tuple[Annotated[int, Field(ge=0, le=23)], Annotated[int, Field(ge=0, le=24)]]
    type: Literal['fixed', 'dynamic']
    price: float = Field(ge=-100, le=1000, allow_inf_nan=False)

    @model_validator(mode='after')
    def check_hours(self):
        """The period must not be empty."""
        if self.hours[0] == self.hours[1]:
            raise ValueError('The hours must be different')
        return self


class Tier(BaseModel):
    """Prices valid from a monthly consumption in kWh"""
    usage: float = Field(alias='from', gt=0, le=1000000, allow_inf_nan=False)
    price: float = Field(ge=-100, le=1000, allow_inf_nan=False)
    fee: float = Field(ge=0, le=10000, allow_inf_nan=False)


class Offer(BaseModel):
    """Offer of a supplier, ct/kWh and EUR per month with VAT"""
    supplier: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    type: Literal['fixed', 'dynamic']
    price: float = Field(ge=-100, le=1000, allow_inf_nan=False)
    fee: float = Field(0, ge=0, le=10000, allow_inf_nan=False)
    balancing: bool = True
    note: str = Field('', max_length=500)
    exit_fee: float | None = Field(None, ge=0, le=100000, allow_inf_nan=False)
    min_usage: float | None = Field(None, ge=0, le=1000000, allow_inf_nan=False)
    max_usage: float | None = Field(None, ge=0, le=1000000, allow_inf_nan=False)
    tiers: list[Tier] = Field([], max_length=20)
    schedule: list[Period] = Field([], max_length=20)

    @model_validator(mode='after')
    def check_values(self):
        """Check the names and limits and sort the tiers."""
        self.supplier, self.name = self.supplier.strip(), self.name.strip()
        if not self.supplier or not self.name:
            raise ValueError('The supplier and the name are required')
        if None not in (self.min_usage, self.max_usage) and self.min_usage > self.max_usage:
            raise ValueError('The minimum consumption is higher than the maximum')
        if len({tier.usage for tier in self.tiers}) < len(self.tiers):
            raise ValueError('Prices by consumption must start from different values')
        self.tiers.sort(key=lambda tier: tier.usage)
        return self


class SqlQuery(BaseModel):
    """SQL query"""
    query: str = Field(min_length=1, max_length=20000)


@app.get('/api/health')
def health():
    """Check that the application works."""
    with db.connect() as conn:
        conn.execute('SELECT 1 FROM meters LIMIT 1')
    return {'status': 'ok'}


@app.get('/api/meters')
def meters():
    """Get the meters."""
    with db.connect() as conn:
        return queries.get_meters(conn)


@app.put('/api/meters/{meter}')
def rename_meter(meter: str, body: MeterName):
    """Change the name of a meter."""
    with db.connect() as conn:
        cursor = conn.execute('UPDATE meters SET name = ?, neto = coalesce(?, neto) WHERE id = ?',
                              (body.name.strip() or None, body.neto, meter))
        if not cursor.rowcount:
            raise HTTPException(404, 'Meter not found')
        return queries.get_meters(conn)


def _check_meter(conn, meter):
    if not conn.execute('SELECT 1 FROM meters WHERE id = ?', (meter,)).fetchone():
        raise HTTPException(404, 'Meter not found')


@app.get('/api/meters/{meter}/tariffs')
def tariffs(meter: str):
    """Get the tariffs of a meter."""
    with db.connect() as conn:
        return costs.get_tariffs(conn, meter)


@app.put('/api/meters/{meter}/tariffs/{valid_from}')
def save_tariff(meter: str, valid_from: date, body: Tariff):
    """Add or replace a tariff."""
    with db.connect() as conn:
        _check_meter(conn, meter)
        costs.save_tariff(conn, meter, valid_from, body.model_dump())
        return costs.get_tariffs(conn, meter)


@app.delete('/api/meters/{meter}/tariffs/{valid_from}')
def delete_tariff(meter: str, valid_from: date):
    """Delete a tariff."""
    with db.connect() as conn:
        conn.execute('DELETE FROM tariffs WHERE meter = ? AND valid_from = ?',
                     (meter, valid_from.isoformat()))
        return costs.get_tariffs(conn, meter)


@app.get('/api/balancing')
def balancing():
    """Get the balancing capacity fees."""
    with db.connect() as conn:
        return costs.get_balancing(conn)


@app.put('/api/balancing/{month}')
def save_balancing(month: Annotated[str, Path(pattern=r'^20\d{2}-(0[1-9]|1[0-2])$')],
                   body: Balancing):
    """Add or change the balancing capacity fee of a month."""
    with db.connect() as conn:
        conn.execute('INSERT OR REPLACE INTO balancing VALUES (?, ?)', (month, body.price))
        return costs.get_balancing(conn)


@app.get('/api/neto')
def get_neto(meter: str):
    """Get the NETO accounting of a meter."""
    with db.connect() as conn:
        return neto.get_summary(conn, meter)


@app.get('/api/plans')
def plans():
    """Get the rates of the grid tariff plans."""
    return grid.PLANS


@app.get('/api/plans/compare')
def compare_plans(meter: str, first: date, last: date, phases: Literal['1', '3'],
                  amperes: Annotated[int, Query(ge=1, le=1000)]):
    """Compare the grid tariff plans."""
    with db.connect() as conn:
        return grid.compare_plans(conn, meter, first, last, int(phases), amperes)


@app.get('/api/offers/compare')
def compare_offers(meter: str, first: date, last: date):
    """Compare the offers of the suppliers."""
    with db.connect() as conn:
        return offers.compare_offers(conn, meter, first, last)


@app.post('/api/offers')
def save_offer(body: Offer):
    """Add an own offer or replace the one with the same supplier and name."""
    with db.connect() as conn:
        offers.save_own_offer(conn, body.model_dump(by_alias=True))
        return offers.get_own_offers(conn)


@app.put('/api/offers/{offer}')
def change_offer(offer: int, body: Offer):
    """Change an own offer."""
    with db.connect() as conn:
        if not offers.save_own_offer(conn, body.model_dump(by_alias=True), offer):
            raise HTTPException(404, 'Offer not found')
        return offers.get_own_offers(conn)


@app.delete('/api/offers/{offer}')
def delete_offer(offer: int):
    """Delete an own offer."""
    with db.connect() as conn:
        if not conn.execute('DELETE FROM offers WHERE id = ?', (offer,)).rowcount:
            raise HTTPException(404, 'Offer not found')
        return offers.get_own_offers(conn)


@app.get('/api/costs')
def compare_costs(meter: str, first: date, last: date):
    """Compare the fixed and the Nord Pool price."""
    with db.connect() as conn:
        return costs.get_costs(conn, meter, first, last)


@app.get('/api/series')
def series(meter: str, first: date, last: date,
           group: Literal['15min', 'hour', 'day', 'month', 'year']):
    """Get the data for a chart."""
    with db.connect() as conn:
        result = queries.get_series(conn, meter, first, last, group)
        meter_tariffs = costs.get_tariffs(conn, meter)
        for bucket in result['buckets']:
            tariff = costs.find_tariff(meter_tariffs, date.fromisoformat(bucket['time'][:10]))
            bucket['fixed_price'] = tariff and tariff['fixed_price']
        return result


@app.get('/api/profile')
def profile(meter: str, first: date, last: date, by: Literal['hour', 'weekday'],
            weekday: Annotated[list[int] | None, Query()] = None):
    """Get the average day or week."""
    with db.connect() as conn:
        return queries.get_profile(conn, meter, first, last, by, weekday)


def _with_prices(result):
    """Retrieve the prices for the new readings, the import succeeds without them too."""
    try:
        result['prices'] = prices.update_prices()
    except prices.PriceError as error:
        result['prices'] = 0
        result['errors'].append(str(error))
    return result


@app.post('/api/import')
def import_directory():
    """Import the files from the import directory."""
    return _with_prices(importer.import_directory())


@app.post('/api/upload')
def upload(meter: Annotated[str, Form()], files: Annotated[list[UploadFile], File()]):
    """Import uploaded files."""
    return _with_prices(importer.import_files(
        (meter.strip(), pathlib.Path(file.filename or '').name, file.file.read) for file in files
    ))


@app.post('/api/sql')
def sql(body: SqlQuery):
    """Run a read-only SQL query."""
    return queries.run_sql(body.query)


app.mount('/', StaticFiles(directory=STATIC, html=True))
