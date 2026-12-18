ARG BUILD_FROM
FROM $BUILD_FROM

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

# Debian/Ubuntu-based image — Playwright's own installer handles the apt
# dependencies automatically here (unlike the Amazon Linux Lambda image,
# which needed a hand-maintained dnf package list).
RUN python3 -m playwright install --with-deps chromium

# Supervisor builds each add-on with ITS OWN FOLDER as the Docker build
# context root (not the whole repo), so core/ can't be COPY'd from the repo
# root here — it's vendored into this folder instead (kept in sync via
# scripts/sync_addon_core.sh at the repo root).
COPY core/ ./core/
COPY scraper_loop.py ./scraper_loop.py
COPY ha_publish.py ./ha_publish.py

CMD ["python3", "scraper_loop.py"]
