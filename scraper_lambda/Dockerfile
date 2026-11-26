FROM public.ecr.aws/lambda/python:3.12

# Chromium's runtime shared-library dependencies on Amazon Linux 2023.
# (This is the part that's genuinely fiddly about Playwright-on-Lambda —
# the browser binary itself is easy to bundle, these system libs are the
# part that's easy to get wrong.)
RUN dnf install -y \
      atk \
      cups-libs \
      gtk3 \
      libXcomposite \
      libXcursor \
      libXdamage \
      libXext \
      libXi \
      libXrandr \
      libXScrnSaver \
      libXtst \
      pango \
      at-spi2-atk \
      at-spi2-core \
      mesa-libgbm \
      libdrm \
      cairo \
      alsa-lib \
      nss \
      nspr \
      libatomic \
    && dnf clean all

RUN pip install --no-cache-dir uv

COPY scraper_lambda/requirements.txt ${LAMBDA_TASK_ROOT}/requirements.txt
RUN uv pip install --system --no-cache -r ${LAMBDA_TASK_ROOT}/requirements.txt

# Bundle the Chromium browser binary into the image itself (not /tmp) so
# there's no runtime download — PLAYWRIGHT_BROWSERS_PATH points here.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers
RUN python -m playwright install chromium

COPY core/ ${LAMBDA_TASK_ROOT}/core/
COPY scraper_lambda/handler.py ${LAMBDA_TASK_ROOT}/

CMD ["handler.lambda_handler"]
