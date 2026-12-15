"""
Web application
"""

from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import db, importer, prices, queries

STATIC = Path(__file__).parent.parent / 'static'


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
        cursor = conn.execute('UPDATE meters SET name = ? WHERE id = ?',
                              (body.name.strip() or None, meter))
        if not cursor.rowcount:
            raise HTTPException(404, 'Meter not found')
        return queries.get_meters(conn)


@app.get('/api/series')
def series(meter: str, first: date, last: date,
           group: Literal['15min', 'hour', 'day', 'month', 'year']):
    """Get the data for a chart."""
    with db.connect() as conn:
        return queries.get_series(conn, meter, first, last, group)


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
        (meter.strip(), Path(file.filename or '').name, file.file.read) for file in files
    ))


@app.post('/api/sql')
def sql(body: SqlQuery):
    """Run a read-only SQL query."""
    return queries.run_sql(body.query)


app.mount('/', StaticFiles(directory=STATIC, html=True))
