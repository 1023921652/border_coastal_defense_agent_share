# syntax=docker/dockerfile:1
# backend 生产镜像：多阶段（builder 装 uv 依赖 → runtime 只带 .venv），
# build context 必须是 backend/ 根：docker build -f docker/Dockerfile -t bcd-backend:1.0 .

# ===== 镜像源开关（默认 daocloud 前缀，不依赖宿主 daemon 的 registry-mirrors）=====
ARG PYTHON_IMAGE=docker.m.daocloud.io/library/python:3.13-slim
# uv 经 pip 安装（daocloud 的 ghcr 代理对 ghcr.io/astral-sh/uv 返 403，
# COPY --from=ghcr 镜像不可用；pip 装的 uv 与官方二进制同源同版）
# 可选 PyPI 镜像（默认空=官方源；uv --frozen 按 lock 内 URL 下载，改源仅部分生效）
ARG UV_DEFAULT_INDEX=""

# ========== builder 阶段：装依赖产出 .venv ==========
FROM ${PYTHON_IMAGE} AS builder
ARG UV_DEFAULT_INDEX
RUN if [ -n "$UV_DEFAULT_INDEX" ]; then pip install --no-cache-dir --index-url "$UV_DEFAULT_INDEX" uv; else pip install --no-cache-dir uv; fi

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# 层缓存关键：先只拷依赖清单装 venv（重层），应用代码后拷
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "$UV_DEFAULT_INDEX" ]; then export UV_DEFAULT_INDEX; fi \
    && uv sync --frozen --no-install-project --no-dev

# ========== runtime 阶段 ==========
FROM ${PYTHON_IMAGE} AS runtime
# tzdata：Linux 上 pip 不装（uv.lock 仅 win32 marker），而 app/core/time.py
# 的 ZoneInfo("Asia/Shanghai") 必需系统 tzdata——同时让日志/系统时钟对齐北京时区
ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 app

WORKDIR /app
# 依赖层：两阶段同基础镜像，venv 内 python symlink 路径一致，复制即用；
# MCP 子进程经 sys.executable -m app.agent.mcp.main stdio spawn，依赖此 venv 完整性
COPY --from=builder --chown=app:app /app/.venv /app/.venv
# 应用层：改代码不破坏依赖缓存（load_dotenv(".env") 相对 WORKDIR，故根=/app）
COPY --chown=app:app app ./app
# 预建运行时写目录（volume 挂载点，须属主 app；named volume 首挂继承镜像内属主）。
# 只 chown 新建目录——COPY 已带 --chown，chown -R 整个 /app 会逐文件扫
# .venv 十几万 inode，分钟级耗时纯属浪费
RUN mkdir -p app/data/chat_history/assets app/data/documents \
             app/data/user_preferences logs \
 && chown -R app:app app/data logs
USER app
EXPOSE 8000
# 健康检查用镜像内 python（slim 无 curl）；/ready 依赖外部服务故用 /health
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3).status==200 else 1)"
# exec 形式前台 uvicorn（PID 1 直收 SIGTERM）；生产约定单 pod 单 worker（MCP 子进程内存）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
