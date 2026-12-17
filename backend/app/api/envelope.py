"""统一响应信封（仅 /api/v1/c2/* 与 /api/v1/agent/*）。

成功：{"code": 200, "msg": "success", "data": <原业务体>}   —— EnvelopeMiddleware 包装
失败：{"code": <5位业务码>, "msg": "...", "data": null}  —— app/core/errors.py 信封分支

HTTP 语义：失败仍返回真实 4xx/5xx 状态码 + 信封体（前端 catch/降级链路依赖状态码）。
码表与契约文档见 backend/docs/api-envelope.md。

为何用纯 ASGI 中间件而非 router 的 route_class：FastAPI ``include_router``
在主 app 的 router 上以默认 APIRoute 重建路由，**不传播子 router 的自定义
route_class**（实测信封静默失效）。中间件在响应出口按前缀包装，与路由
装配方式无关；纯 ASGI（非 BaseHTTPMiddleware）避免子 task contextvar
丢失的已知问题。
"""
from __future__ import annotations

import json

# 信封生效前缀（指控平台 / 智能体平台）；app/core/errors.py 复用同一常量防漂移。
# voice WS /api/v3/voice/session 不在信封范围（WS 无 HTTP 响应体）。
ENVELOPE_PREFIXES = ("/api/v1/c2", "/api/v1/agent")


def is_envelope_path(path: str) -> bool:
    return path.startswith(ENVELOPE_PREFIXES)


class EnvelopeMiddleware:
    """ASGI 中间件：命中前缀的 2xx JSON 响应整体装进信封 data 字段。

    - 异常路径（4xx/5xx）不包装——app/core/errors.py 的信封分支已产出
      最终错误信封，中间件原样透传，不会二次包装；
    - body 帧聚合到 more_body=False 再处理：RequestIdMiddleware
      （BaseHTTPMiddleware）会把下游响应转成多帧流式发送，不能只看首帧；
      聚合后 JSON 解析失败（真流式/非 JSON，两前缀下不存在，防御）则
      start + 聚合 body 原样透传。
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not is_envelope_path(scope["path"]):
            await self.app(scope, receive, send)
            return

        state: dict = {}

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                state["start"] = message  # 缓存，待 body 聚合完成后决定是否重装
                return
            if message["type"] == "http.response.body":
                state.setdefault("chunks", []).append(message.get("body", b""))
                if message.get("more_body", False):
                    return  # 等待后续帧
                start = state.pop("start")
                body = b"".join(state.pop("chunks"))
                wrapped = self._wrap_if_ok(start, body)
                if wrapped is not None:
                    new_start, new_body = wrapped
                    await send(new_start)
                    await send({"type": "http.response.body", "body": new_body})
                    return
                # 透传（HTTP 语义等价：多帧聚合成单帧 complete body）
                await send(start)
                await send({"type": "http.response.body", "body": body})
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)

    @staticmethod
    def _wrap_if_ok(start: dict, body: bytes):
        """2xx JSON body → 信封（重算 Content-Length）；否则返回 None 透传。"""
        if not (200 <= start["status"] < 300):
            return None
        headers = start.get("headers") or []
        content_type = next(
            (v for k, v in headers if k.lower() == b"content-type"), b""
        )
        if b"json" not in content_type:
            return None
        try:
            payload = json.loads(body)
        except (ValueError, TypeError):
            return None
        wrapped = json.dumps(
            {"code": CODE_OK, "msg": "success", "data": payload},
            ensure_ascii=False,
        ).encode("utf-8")
        new_headers = [
            (k, v)
            for k, v in headers
            if k.lower() != b"content-length"
        ]
        new_headers.append((b"content-length", str(len(wrapped)).encode()))
        new_start = dict(start)
        new_start["headers"] = new_headers
        return new_start, wrapped


# ============ 5 位业务码表（单一真相源；规则：HTTP 状态 3 位 + 序号 2 位）============
CODE_OK = 200  # 真实指控信封成功码（与 HTTP 200 数值巧合相同，属业务码）
STATUS_TO_CODE: dict[int, int] = {
    400: 40002,  # 业务拒绝（如「尚无处置方案，不能终结」）
    401: 40101,  # 未认证 / token 失效
    403: 40301,  # 无权限（预留）
    404: 40401,  # 资源不存在
    413: 41301,  # 请求体超限（单批航迹 >200）
    422: 40001,  # 参数缺失 / 校验失败
    429: 42901,  # 限流（预留）
    500: 50001,  # 内部错误
    503: 50301,  # 服务不可用（预留）
}
CODE_UNMAPPED = 50000  # 未登记状态码的兜底段
