FROM python:3.12-slim
WORKDIR /app

# Build deps + Playwright system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libxkbcommon0 \
    libxcomposite1 libxdamage1 libxrandr2 libgbm1 libpango-1.0-0 \
    libcairo2 libasound2 libx11-xcb1 libxcb-dri3-0 \
    fonts-liberation fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Install Playwright browser without system deps (already installed above)
RUN playwright install chromium

COPY . .
CMD ["python", "-m", "src.main"]
