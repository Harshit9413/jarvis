# Jarvis in a container: browser HUD, typed chat and voice (mic + speaker through the host's PipeWire/PulseAudio).
# Desktop control (opening host apps, reminder pop-ups, volume, shutdown) does not work from inside a container.
# Build and run with compose.yaml; see "Running in Docker" in docs/SYSTEM.md.
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DEBIAN_FRONTEND=noninteractive

# arecord/aplay + the ALSA->PulseAudio bridge (voice), pdftotext (PDF knowledge base), libgomp (Whisper)
RUN apt-get update \
 && apt-get install -y --no-install-recommends alsa-utils libasound2-plugins poppler-utils libgomp1 \
 && rm -rf /var/lib/apt/lists/*
COPY docker/asound.conf /etc/asound.conf

WORKDIR /app
COPY requirements.lock .
# Google Chrome for the automation browser (needs root, so before USER)
RUN pip install -r requirements.lock \
 && playwright install --with-deps chrome \
 && rm -rf /var/lib/apt/lists/*

# Same UID as the host user, so files in the mounted workspace belong to you and the audio socket lets us in.
ARG UID=1000
ARG GID=1000
RUN groupadd -g "$GID" jarvis && useradd -m -u "$UID" -g "$GID" jarvis \
 && mkdir -p /data /home/jarvis/.cache /home/jarvis/jarvis_workspace /home/jarvis/jarvis_knowledge \
 && chown -R jarvis:jarvis /data /home/jarvis

COPY --chown=jarvis:jarvis . .
USER jarvis

ENV JARVIS_MEMORY=/data/jarvis_memory.db JARVIS_BROWSER_HEADLESS=1
EXPOSE 8765
CMD ["python", "-m", "ui.server", "--no-browser"]
