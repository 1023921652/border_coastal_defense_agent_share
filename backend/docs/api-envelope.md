# 统一响应信封契约（/api/v1/c2/* 与 /api/v1/agent/*）

指控平台（`/api/v1/c2/*`）与智能体平台（`/api/v1/agent/*`）全部 HTTP 接口
严格采用统一响应信封。实现单一真相源在 `app/api/envelope.py`（常量与中间件）
与 `app/core/errors.py`（异常分支）。

## 信封定义

```jsonc
// 成功（HTTP 2xx；与真实指控信封 {"code":200,"msg":"success","data":{}} 对齐）
{ "code": 200, "msg": "success", "data": { ...原业务体 } }

// 失败（HTTP 4xx/5xx 真实状态码 + 信封体，code 非 200）
{ "code": 40001, "msg": "参数校验失败：body.situation_id Field required", "data": null }
```

- `code`：200=成功（真实指控信封成功码，与 HTTP 200 数值巧合相同但属业务码）；失败为 5 位业务码（规则：HTTP 状态 3 位 + 序号 2 位）
- `msg`：提示信息（成功恒 `"success"`；失败为中文提示）
- `data`：业务数据（失败时 `null`；422 校验失败时为 `{"errors": [...]}` 明细）

**失败仍返回真实 4xx/5xx 状态码**——前端 axios 错误拦截器 / catch 降级链路
依赖 HTTP 状态码；`code` 供业务侧精细分支。

## 5 位业务码表

| code | HTTP | message | 适用端点 |
|---|---|---|---|
| 200 | 2xx | success | 全部成功 |
| 40001 | 422 | `参数校验失败：{loc 首条摘要}` | 全部（pydantic 校验 + 手动空串校验） |
| 40002 | 400 | 端点自定义（如「该态势尚无处置方案，不能评审」） | 业务拒绝（无方案 report-review 等） |
| 40101 | 401 | Not authenticated（无 token，oauth2 auto_error） | 鉴权端点（c2 state/script；其余 agent 端点 2026-11 起免鉴权，认证预留） |
| 40102 | 401 | `token invalid: ...`（签名错误/过期等解码失败，reason=invalid_token） | 同上 |
| 40103 | 401 | `access token required`（token type 非 access，reason=wrong_token_type） | 同上 |
| 40104 | 401 | `missing claims: ...`（claims 缺失/畸形，reason=malformed_token） | 同上 |
| 40105 | 401 | token 已撤销（jti 黑名单 / 用户级强制登出，reason=token_revoked） | 同上 |
| 40301 | 403 | 无访问权限 | 预留 |
| 40302 | 403 | `scope '...' required`（require_scope，reason=insufficient_scope） | 挂 scope 校验的端点 |
| 40303 | 403 | `token tenant does not match path enterprise`（assert_tenant，reason=cross_tenant） | 带 eid 路径校验端点 |
| 40401 | 404 | 端点自定义（如「态势记录不存在或已过期」「任务 xx 不存在」） | coa-post / task-complete / report-review / coa 回读 / target-history（uuid 不在窗） |
| 41301 | 413 | 单批航迹目标超上限（>200） | tracks |
| 42901 | 429 | 请求过于频繁 | 预留（限流挂载时启用） |
| 50001 | 500 | 服务器内部错误，请稍后重试 | 兜底 + 写库失败端点 |
| 50000 | 其他 5xx | 服务异常 | 未登记状态码兜底 |

细分逃生舱：端点 `raise HTTPException(status_code, detail={"code": 40402, "message": "..."})`
时 dict 内 code/message 优先于状态码映射（`errors.py::_envelope_code_and_message`）。
**code 必须是 int 业务码**（数字字符串宽松兼容）；非数字值（字符串枚举等）
自动回退状态码中央映射 + WARN 日志，handler 自身绝不 500。auth deps 的
401xx/403xx 抛点另附 `reason` 字符串枚举字段（机器可读细分，仅存在于
非信封路径的 `{"detail": ...}` 内，信封三键结构不透出）。

## 路径映射（2026-11 从 /api/v3 迁移，直接切换无兼容期）

| 新路径 | 方法 | 鉴权 | 说明 |
|---|---|---|---|
| /api/v1/c2/state | GET | ✅ | 仿真态势快照 + events 增量 |
| /api/v1/c2/script/start \| /stop | POST | ✅ | 剧本启停 |
| /api/v1/c2/situation | POST | 免 | 态势卡推送（研判链每轮） |
| /api/v1/c2/coa-result | POST | 免 | 处置方案结果推送（三键 targetPlans；**幂等**：同帧重推跳过入环返现 seq；算子 \| error 恰一） |
| /api/v1/c2/report-result | POST | 免 | 任务简报推送（md \| error 恰一） |
| /api/v1/c2/target-history | GET | 免 | 目标历史航迹（窗口 TTL 内存量） |
| /api/v1/c2/scenario \| /knowledge | GET | 免 | 想定/知识库分发（data 内保留 {version, data} 结构） |
| /api/v1/agent/tracks | POST | 免 | 增量航迹发布（认证预留） |
| /api/v1/agent/coa-request | POST | 免 | 方案生成请求（6.2 异构 targets；认证预留；幂等=否） |
| /api/v1/agent/coa-post | POST | 免 | 方案任务下发（6.4 修订：预校验 + 落卡行 task_id+override，不回环推帧；同 taskId 重推幂等，换 taskId 清旧简报） |
| /api/v1/agent/task-complete | GET | 免 | 任务终结通知（认证预留，?taskId=） |
| /api/v1/agent/situation/{sid}/coa | GET | 免 | 方案与评审回读（structured/override/expert_review 四键直传；PUT 回写已随 V1.0 tasks 契约退役） |
| /api/v1/agent/situation/report-review | POST | 免 | 专家评审回传（认证预留） |

WS `/api/v3/voice/session` **不在信封范围**（WS 无 HTTP 响应体，close code
4401/4409/4429 协议不变）。

## 实现机制与铁律

- **成功路径**：`EnvelopeMiddleware`（纯 ASGI，`app/main.py` 挂载）在响应
  出口按前缀包装 2xx JSON body。**不能用 router 的 `route_class`**：
  FastAPI `include_router` 在主 app 上以默认 APIRoute 重建路由，不传播子
  router 的自定义 route_class（实测信封静默失效）。
- **失败路径**：`app/core/errors.py` 三个 exception handler 各有信封分支
  （优先级：信封前缀 → OpenAI `/v1/chat` 分支 → FastAPI 默认 `{"detail"}`）。
- **新增平台端点**：路由挂在 `/api/v1/c2` 或 `/api/v1/agent` 前缀下即自动
  进信封（middleware 按前缀匹配，与挂载方式无关）；错误抛 `HTTPException`
  自动走信封分支。
- **消费方解包**：backend 内部回环 `app/c2/client.py::_unwrap_envelope`；
  admin `request.ts` 响应拦截器按 `url.startsWith('/v1/c2')||('/v1/agent')`
  解包返回 `data`（业务层零改动）。

## 与其他错误契约的边界

| 路径 | 错误格式 | 说明 |
|---|---|---|
| /api/v1/c2、/api/v1/agent | 本信封 | 失败 4xx/5xx + {code,msg,data} |
| operator :8005 /api/v1/operators/* | `{"error":{code,message,operator}}` | 算子接口规范 V1.0，独立服务不改 |
| /v1/chat、/v1/rag 等 | OpenAI `{"error":{message,type,code}}` | OpenAI 兼容契约 |
| /v1/auth 及其余 | FastAPI `{"detail": ...}` | 保持默认 |
