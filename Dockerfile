FROM node:22-bookworm-slim AS web
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 CHATDBT_DATA_DIR=/data
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt +    && groupadd --system chatdbt && useradd --system --gid chatdbt chatdbt +    && install -d -o chatdbt -g chatdbt /data
COPY backend/ ./backend/
COPY --from=web /build/dist ./frontend/dist
USER chatdbt
VOLUME ["/data"]
EXPOSE 8000
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
