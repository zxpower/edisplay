FROM python:3.14-slim

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app app
COPY static static
RUN printf '#!/bin/sh\ncd /srv && exec python -m app.cli\n' > /usr/local/bin/import \
    && chmod +x /usr/local/bin/import \
    && useradd --create-home edisplay \
    && mkdir /data \
    && chown edisplay /data

USER edisplay
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8000

HEALTHCHECK --start-period=10s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health', timeout=5)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
