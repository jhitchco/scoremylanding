# Web image: the public site (Railway `web`, SML_LOOKUP=0) or the private lookup server.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DEBRIEF_CACHE=/data/cache DEBRIEF_OUT=/data/out DEBRIEF_TAILS_FILE=/app/tails.txt

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && useradd --create-home --uid 1000 debrief \
 && mkdir -p /data && chown debrief /data

COPY debrief debrief
COPY server server
COPY site site
COPY tests tests
COPY tails.txt .
# A failing Python test fails the build, so Railway never deploys it (this replaces CI).
# The JS tests need Node and run in the collector image.
RUN rm -rf site/data && DEBRIEF_OUT=/tmp/test-out python -m unittest discover -s tests && rm -rf tests /tmp/test-out

USER debrief
# No VOLUME: Railway rejects it (use a Railway volume). PORT comes from Railway, 8000 elsewhere.
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/api/health' % __import__('os').environ.get('PORT','8000'),timeout=4).status==200 else 1)"
CMD ["sh", "-c", "exec uvicorn server.app:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
