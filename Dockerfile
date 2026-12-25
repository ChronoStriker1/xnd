FROM python:3.14-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg mame-tools \
    && rm -rf /var/lib/apt/lists/*

COPY host/ /app/

ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python3", "/app/nlserve.py"]
