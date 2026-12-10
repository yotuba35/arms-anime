FROM python:3.13-slim AS base
WORKDIR /opt/arms
ENV ARMS_DATA=/data PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt pyproject.toml README.md LICENSE ./
COPY arms ./arms
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir --no-deps .
RUN mkdir /data /snapshot && chown 10001:10001 /data /snapshot
USER 10001:10001
ENTRYPOINT ["arms"]
CMD ["daemon", "--mode", "dry-run"]

FROM base AS media
USER root
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
USER 10001:10001

FROM media AS test
COPY requirements-test.txt ./
COPY tests ./tests
USER root
RUN pip install --no-cache-dir -r requirements-test.txt
USER 10001:10001
ENTRYPOINT ["python", "-m", "pytest"]
CMD ["-q", "-p", "no:cacheprovider"]

FROM base AS discord
COPY requirements-discord.txt ./
USER root
RUN pip install --no-cache-dir -r requirements-discord.txt
USER 10001:10001
ENTRYPOINT ["python", "-m", "arms.discord_bot"]
CMD []

FROM base AS runtime
