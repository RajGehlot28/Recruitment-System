FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY pyproject.toml ./
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir -e .

COPY . .

EXPOSE 8001
CMD ["uvicorn", "agent_app.main:app", "--host", "0.0.0.0", "--port", "8001"]
