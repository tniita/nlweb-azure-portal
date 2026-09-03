# Build context = the NLWeb repo root, i.e. the patched clone (see deploy/build.sh)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000 \
    NLWEB_LOGGING_PROFILE=production

WORKDIR /app

COPY AskAgent/python/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY config/ /app/config/
COPY static/ /app/static/
COPY AskAgent/ /app/AskAgent/

# Qdrant refuses to open a local store that still holds a stale lock file.
RUN rm -f /app/AskAgent/data/db/.lock

WORKDIR /app/AskAgent/python
EXPOSE 8000
CMD ["python", "-m", "webserver.aiohttp_server"]
