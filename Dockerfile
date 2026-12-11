FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir -e ".[llm,ml,dbt,orchestration,dashboard]"

COPY config ./config
COPY dbt ./dbt
COPY orchestration ./orchestration
COPY dashboard ./dashboard
COPY eval ./eval

# data/ is a mounted volume: bronze files and the DuckDB warehouse live outside the image.
VOLUME ["/app/data"]
CMD ["secdelta", "--help"]
