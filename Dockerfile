FROM python:3.12-slim

WORKDIR /app

# 安装系统依赖（akshare / lxml 编译需要）
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p data logs output

EXPOSE 8501

ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1
# NGA 登录 Cookie（必填；也可挂载 data/nga_cookie.txt）
ENV NGA_COOKIE=""
# 可选 LLM
ENV MINIMAX_API_KEY=""
ENV FEISHU_WEBHOOK=""

CMD ["python", "cli.py", "--help"]
