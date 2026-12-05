# Reproducible runtime: pinned base image line + fully pinned dependency tree.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-deps -r requirements.txt && pip check

COPY pyproject.toml .
COPY src ./src
COPY tests ./tests
COPY examples ./examples

# Unprivileged user; data/ and out/ writable for any mounted uid.
RUN useradd --create-home app && mkdir -p data out && chmod 777 data out
USER app

ENTRYPOINT ["python", "-m", "src.main"]
CMD ["run", "--requests", "100000", "--seed", "42"]
