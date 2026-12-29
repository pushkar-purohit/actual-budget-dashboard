FROM ubuntu:24.04
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3 python3-requests poppler-utils tzdata \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY service.py statements.py forecast.py /app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python3", "/app/service.py"]
