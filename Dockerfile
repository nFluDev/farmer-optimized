FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PORT=5555
ENV DOCKER_CONTAINER=1

WORKDIR /app

# Install PostgreSQL & Redis client drivers
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt

# Copy application and game assets
COPY . /app

EXPOSE 5555

CMD ["python3", "server.py"]
