ARG BUILD_FROM
FROM $BUILD_FROM

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY ski-mcp-scraper-addon/requirements.txt ./requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

# Debian/Ubuntu-based image — Playwright's own installer handles the apt
# dependencies automatically here (unlike the Amazon Linux Lambda image,
# which needed a hand-maintained dnf package list).
RUN python3 -m playwright install --with-deps chromium

COPY core/ ./core/
COPY ski-mcp-scraper-addon/scraper_loop.py ./scraper_loop.py

CMD ["python3", "scraper_loop.py"]
