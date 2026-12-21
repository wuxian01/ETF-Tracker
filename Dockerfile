FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd -m tracker && mkdir /app/data && chown tracker /app/data
COPY alembic.ini .
COPY migrations migrations
COPY app app
COPY static static
USER tracker
CMD ["python", "-m", "app", "serve"]
