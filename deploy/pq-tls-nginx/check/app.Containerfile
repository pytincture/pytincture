# PyTincture for check.sh: dependencies from uv.lock (hash-checked), then the
# wheel built from this checkout, behind Nginx on 127.0.0.1:8070.
FROM docker.io/library/python:3.13-slim-trixie@sha256:e123d49d13f666b842ae2b925bf30703910481c67c89edc0a6b42e09d2b2168d
COPY requirements.txt *.whl /src/
RUN pip install --no-cache-dir --require-hashes -r /src/requirements.txt \
 && pip install --no-cache-dir --no-deps /src/*.whl \
 && mkdir -p /app/apps
COPY service.py /app/service.py
WORKDIR /app
# Uvicorn trusts X-Forwarded-For from 127.0.0.1 (its default), which is Nginx.
CMD ["python", "-m", "uvicorn", "service:app", "--host", "127.0.0.1", "--port", "8070", "--no-access-log"]
