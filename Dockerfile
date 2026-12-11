# Single-service image: NSE AI Insights (Python) + flow terminal (Node 22).
# Render runs this container; start.sh launches both processes inside it,
# so the dashboard proxies the terminal same-origin — one public URL,
# no cross-service address needed.

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Node.js 22 (flow needs >= 22.5 for node:sqlite) via the official NodeSource setup.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
 && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
 && apt-get install -y --no-install-recommends nodejs \
 && node --version && npm --version \
 && apt-get purge -y curl gnupg && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python deps first (better layer caching).
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Flow deps (package files first for caching, then the rest comes with COPY . .).
COPY flow/package.json flow/package-lock.json flow/
RUN cd flow && npm install --no-audit --no-fund --omit=dev

COPY . .

EXPOSE 10000

CMD ["sh", "start.sh"]
