# MinerU 3.4.4 CPU 推理镜像（对齐宿主 E:/minerU 已验证环境：Python 3.11 + mineru 3.4.4 + torch 2.8.0 CPU）。
# ⚠️ 版本铁律：禁升 mineru 4.x（已移除 /file_parse 同步端点，backend app/agent/rag/parser/client.py 契约破坏）。
# build：docker compose -f docker/compose.yml build mineru（context = backend/ 根）
FROM docker.m.daocloud.io/library/python:3.11-slim

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple

# 系统库：libgomp1(torch OpenMP) + libglib2.0-0/libgl1/libsm6/libxext6(opencv 运行时)，slim 均不带
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 libglib2.0-0 libgl1 libsm6 libxext6 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 mineru

# 用 uv 装（PubGrub 解析器 + 并行下载）：pip 对 mineru[core] 的 gradio/pandas 约束交叉
# 会逐版本回溯重下 60MB+ 轮子（慢网下 build 半小时起步），uv 秒级定解（宿主 E:/minerU
# 环境同为 uv 装出，解析结果一致）
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" uv

# 依赖钉版（与宿主实证版本一致），拆两条消除双源歧义：
# - torch/torchvision ==x+cpu：+cpu 本地版本号只存在于 PyTorch CPU 源（防拉 2.5GB CUDA
#   变体），单独走 pytorch 源安装，不与阿里源混查
# - onnxruntime 随 mineru[core] extras 自带，显式钉版防解析漂移（MFR 公式识别依赖）
RUN uv pip install --system --index-url https://download.pytorch.org/whl/cpu \
      "torch==2.8.0+cpu" "torchvision==0.23.0+cpu"
RUN uv pip install --system --index-url "${PIP_INDEX_URL}" \
      "onnxruntime==1.27.0" \
      "mineru[core]==3.4.4" \
      "six"

# 静态模型配置（无 api_key——宿主 E:/minerU/mineru.json 含密钥严禁进镜像）
COPY --chown=mineru:mineru docker/mineru/mineru.json /home/mineru/mineru.json

# 零网络模型解析：MINERU_MODEL_SOURCE=local（env 最优先于 config）→ 读 ~/mineru.json 的
# models-dir.pipeline 直接命中挂载权重（compose bind mount E:/minerU/models → /mineru_models），
# 永不触发联网下载；MINERU_DEVICE_MODE 强制 CPU 设备
ENV MINERU_MODEL_SOURCE=local \
    MINERU_DEVICE_MODE=cpu \
    TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1

USER mineru
WORKDIR /home/mineru
EXPOSE 8000
# slim 无 curl，照抄 backend/docker/Dockerfile 的 python urllib 探活先例；
# 只探 /docs HTTP 活性（纯 FastAPI 路由不触发模型加载）——首调模型懒加载分钟级慢，
# 不因 healthcheck 误判 unhealthy
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
  CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/docs',timeout=3).status==200 else 1)"

# exec 形式前台运行（PID 1 直收 SIGTERM）
CMD ["mineru-api", "--host", "0.0.0.0", "--port", "8000"]
