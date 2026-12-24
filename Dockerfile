FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    HOST=0.0.0.0 \
    PORT=7860

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 预建输出目录并确保非 root 可写（兼容 Hugging Face Spaces 权限要求）
RUN mkdir -p /app/data /app/docs /app/logs && chmod -R 777 /app/data /app/docs /app/logs

EXPOSE 7860

# 默认每 180 秒（3 分钟）自动刷新；如需私密访问，在平台 Secrets 配置 LIVE_ACCESS_TOKEN
CMD ["sh", "-c", "python live_server.py --host 0.0.0.0 --port ${PORT:-7860} --interval ${REFRESH_INTERVAL:-180} --refresh-now"]
