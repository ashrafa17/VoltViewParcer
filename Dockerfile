# The bill reader: FastAPI app served by uvicorn on $PORT, or 80 if PORT isn't set.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY mappings ./mappings

EXPOSE 80
# No access log: the app writes nothing about uploads to logs.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-80} --no-access-log"]
