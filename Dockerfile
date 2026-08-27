# cadquery-ocp pulls in vtk (~150MB combined) so a Docker build is more
# reliable across hosts than a plain buildpack. Render, Railway, Fly.io all
# support "deploy from Dockerfile" directly.
FROM python:3.12-slim

# OCP/vtk need a couple of system libs to run headless
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglu1-mesa libxrender1 libxext6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PORT=5000
EXPOSE 5000

CMD ["gunicorn", "-b", "0.0.0.0:5000", "--timeout", "120", "app:app"]
