# The anime catalog web page (`main.py anime serve`) for the home server.
# See deploy/DEPLOY.md.
FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
COPY nyaa_checker ./nyaa_checker

# Runs as user 1000, which owns deploy/server-data on the server.
RUN useradd --uid 1000 --create-home app && mkdir -p db logs && chown -R app:app /app
USER app

EXPOSE 8000
CMD ["python", "main.py", "anime", "serve", "--host", "0.0.0.0", "--port", "8000", "--refresh-hours", "12"]
