# Printing Press web: generatore web dei PDF di stampa delle carte MTG custom
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-liberation fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY webapp/requirements.txt webapp/requirements.txt
RUN pip install --no-cache-dir -r webapp/requirements.txt

COPY mtg_deck_images.py mtg_custom_card.py ./
COPY webapp/ webapp/

RUN useradd --uid 10001 --create-home app && mkdir -p /data && chown app /data
USER app

ENV DATA_DIR=/data PYTHONUNBUFFERED=1 PORT=8080
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn webapp.app:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips '*'"]
