
FROM python:3.15-slim

# Apply the Debian security update for zlib
RUN apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade zlib1g \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt \
    && python -m pip uninstall -y pip

COPY app.py postgres_db.py ./

ENV PYTHONDONTWRITEBYTECODE=1 HOME=/app/instance
RUN install -d -m 0700 -o 10001 -g 10001 /app/instance
USER 10001:10001

EXPOSE 5000

CMD ["gunicorn", "--bind", "0.0.0.0:5000", "app:app"]
