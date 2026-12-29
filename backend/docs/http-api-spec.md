# HTTP 接口文档

> **⚠️ 本文档已废弃（2026-11-20）**：所述为 2026-11 规范 v2 契约（situation_id 1~999、
> `/api/v1/agent/situation/coa-request`、战术库 tactic_ids 等均已退役）。现行契约为
> **接口文档 V1.0 + 算子接口规范 V1.0**（camelCase / situationId 1~9999 / type uav|boat /
> 经纬度 + m / m/s / 任务链 taskId 指控携带）；路径映射与信封码表见
> `backend/docs/api-envelope.md`，链路语义见 `backend/CLAUDE.md`。本文档仅存档不维护。

版本：V1.0　|　编写人：智能体平台组　|　日期：2026-11-06

## 1 文档说明

### 1.1 文档信息

| 项目 | 内容 |
|---|---|
| 文档名称 | HTTP 接口文档（指控平台 × 智能体平台） |
| 文档版本 | V1.0 |
| 编写人 | 智能体平台组 |
| 编写日期 | 2026-11-06 |
| 文档状态 | 已发布 |

### 1.2 修订记录

| 版本 | 日期 | 修订人 | 修订内容 |
|---|---|---|---|
| V1.0 | 2026-11-06 | 智能体平台组 | 初始版本：指控 5 接口 + 智能体 4 接口 |

### 1.3 通信协议与编码

- 协议：HTTP
- 请求方式：GET、POST
- 数据格式：请求体与响应体均为 `application/json; charset=UTF-8`
- 字符编码：UTF-8
- 超时时间：建议客户端连接超时 5s，读取超时 15s（推送类接口服务端均毫秒级返回；生成类为异步派发不阻塞）

### 1.4 公共请求头

| Header | 必填 | 类型 | 说明 |
|---|---|---|---|
| Content-Type | 是（含请求体时） | String | 固定为 `application/json; charset=UTF-8` |
| Authorization | 否 | String | 预留。本期所有接口免认证，携带 `Bearer {token}` 亦被忽略 |

### 1.5 认证与鉴权

本期所有接口**暂不启用认证**（文档所列 9 接口均可直连调用）。认证机制预留：启用后需在请求头携带 `Authorization: Bearer {token}`，token 过期返回业务码 40101。

### 1.6 公共响应结构（统一信封）

```json
{
  "code": 0,
  "message": "success",
  "data": { }
}
```

- 成功：HTTP 2xx，`code=0`，`data` 为业务数据
- 失败：HTTP 4xx/5xx 真实状态码 + `code` 非 0 + `data` 为 `null`（422 校验失败时 `data` 为 `{"errors":[...]}` 明细）

### 1.7 公共错误码表

| code | HTTP | 含义 | 说明 / 处理建议 |
|---|---|---|---|
| 0 | 2xx | 成功 | — |
| 40001 | 422 | 参数校验失败 | 检查必填字段/类型/枚举值；message 含首条错误位置 |
| 40002 | 400 | 业务拒绝 | 如「该态势尚无处置方案，不能终结」 |
| 40101 | 401 | 未认证 | 预留（认证启用后生效） |
| 40301 | 403 | 无权限 | 预留 |
| 40401 | 404 | 态势记录不存在或已过期 | 检查 situation_id（可能已被 999 槽位顶替） |
| 41301 | 413 | 单批航迹目标超上限 | 单批 ≤200 目标，拆批重发 |
| 42901 | 429 | 请求过于频繁 | 预留 |
| 50001 | 500 | 服务器内部错误 | 稍后重试 |
| 50000 | 其他 5xx | 服务异常 | 未登记兜底 |

## 2 接口列表

| 编号 | 模块 | 接口名称 | 方法 | 路径 |
|---|---|---|---|---|
| API-001 | 指控平台 | 态势卡片推送 | POST | /api/v1/c2/card |
| API-002 | 指控平台 | 处置方案推送 | POST | /api/v1/c2/coa-result |
| API-003 | 指控平台 | 复盘简报推送 | POST | /api/v1/c2/report-result |
| API-004 | 指控平台 | 想定上下文获取 | GET | /api/v1/c2/scenario |
| API-005 | 指控平台 | 知识库获取 | GET | /api/v1/c2/knowledge |
| API-006 | 智能体平台 | 多目标航迹点推送 | POST | /api/v1/agent/tracks/publish |
| API-007 | 智能体平台 | 处置方案生成请求 | POST | /api/v1/agent/situation/coa-request |
| API-008 | 智能体平台 | 任务结束通知 | GET | /api/v1/agent/situation/task-complete |
| API-009 | 智能体平台 | 专家处置方案合理性评审 | POST | /api/v1/agent/situation/report-review |
| API-010 | 智能体平台 | 处置方案与评审回读 | GET | /api/v1/agent/situation/{sid}/coa |

## 3 指控接口

### 3.1 API-001 态势卡片推送

#### 3.1.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 态势卡片推送 |
| 接口描述 | 指控平台向智能体平台推送研判产出的态势卡片；智能体平台归一化入帧序列（大屏轮询消费）并落库。重复推送生成新帧（seq 递增），不幂等 |
| 请求路径 | /api/v1/c2/card |
| 请求方法 | POST |
| 是否需要认证 | 否（预留） |
| 幂等性 | 否（重复推送重复入帧序列，seq 单调递增） |
| 频率限制 | 无硬限制（研判节拍约 30s/轮） |

#### 3.1.2 路径参数

无。

#### 3.1.3 查询参数

无。

#### 3.1.4 请求体

| 参数名 | 类型 | 必填 | 示例值 | 说明 |
|---|---|---|---|---|
| situation_id | String | 是 | "87" | 态势唯一编号（1~999 纯数字字符串，循环取号） |
| priority | String | 是 | "P0" | 态势等级：P0（严重）/ P1（高）/ P2（一般） |
| headline | String | 是 | "多目标逼近警戒锚地" | 态势标题（≤60 字） |
| generated_at | String | 否 | "2026-11-05 14:00:00" | 卡片生成时刻 |
| targets | Array | 否 | 见 3.1.5 | 目标列表（透传）。元素主要字段：tid（目标主键）、name、type、iff（friendly/hostile/unknown）、intent_label（意图标签）、intent_confidence、threat_index（0~1）、threat_level_label、status、domain、position{x,y,lon,lat,speed,heading}、alerts[] |
| synthesis | Object | 否 | 见 3.1.5 | 综合态势（透传）。主要字段：global_threat_level（low/moderate/high/severe）、global_level_label、text、ai_assess（AI 研判文案，null 表示本轮无 AI 增强）、alerts[]、priority_order[]、main_attack_bearing、main_attack_text、asset_threats |
| degraded_targets | Array&lt;String&gt; | 否 | ["T-03"] | 本轮研判降级目标清单（透传） |

> 容忍字段演进：除前三个钉住字段外其余字段原样透传存储，新增字段无需协商。

#### 3.1.5 请求示例

```http
POST /api/v1/c2/card HTTP/1.1
Content-Type: application/json; charset=UTF-8

{
  "situation_id": "87",
  "priority": "P0",
  "headline": "三目标协同逼近海上油气平台",
  "generated_at": "2026-11-05 14:00:00",
  "targets": [
    {
      "tid": "T-17",
      "name": "不明武装快艇",
      "type": "fast_boat",
      "iff": "hostile",
      "intent_label": "挑衅试探",
      "threat_index": 0.87,
      "threat_level_label": "严重",
      "position": {"x": 12.4, "y": 8.1, "lon": 121.76, "lat": 31.27, "speed": 18.5, "heading": 225}
    }
  ],
  "synthesis": {
    "global_threat_level": "severe",
    "global_level_label": "严重",
    "text": "3 艘不明快艇高速逼近油气平台，最近 12.4km…",
    "ai_assess": "判断为协同挑衅试探，建议立即软杀伤先导…",
    "priority_order": ["T-17", "T-21", "T-01"]
  },
  "degraded_targets": []
}
```

#### 3.1.6 响应参数

| 字段名 | 类型 | 说明 |
|---|---|---|
| code | Integer | 0 表示成功 |
| message | String | 提示信息 |
| data.ok | Boolean | 是否已入帧 |
| data.seq | Integer | 帧序号（全局单调递增，增量轮询游标） |

#### 3.1.7 响应示例

```json
{ "code": 0, "message": "success", "data": { "ok": true, "seq": 1024 } }
```

#### 3.1.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 40001 | 参数校验失败 | situation_id/priority/headline 缺失或不合规 |

### 3.2 API-002 处置方案推送

#### 3.2.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 处置方案推送 |
| 接口描述 | 智能体平台方案生成完成后向指控平台回推处置方案结果帧（成功 md / 失败 error 恰给其一）；指控大屏轮询后弹方案模态框。同 situation_id 重推覆盖 |
| 请求路径 | /api/v1/c2/coa-result |
| 请求方法 | POST |
| 是否需要认证 | 否（预留） |
| 幂等性 | 是（同 situation_id 后写覆盖） |
| 频率限制 | 无硬限制 |

#### 3.2.2 路径参数 / 3.2.3 查询参数

无。

#### 3.2.4 请求体

| 参数名 | 类型 | 必填 | 示例值 | 说明 |
|---|---|---|---|---|
| situation_id | String | 是 | "87" | 态势编号 |
| md | String | 否 | "## 处置方案\n…" | 方案正文 Markdown。**与 error 二选一**（必给恰一个） |
| error | String | 否 | "方案生成失败：航迹窗口已过期" | 失败文案。**与 md 二选一** |
| card | Object | 否 | {"priority":"P0","headline":"…","generated_at":"…","targets":[…]} | 关联态势卡摘要（priority/headline/generated_at/targets 四字段） |
| structured | Object | 否 | {…} | 方案结构化数据（算子底稿：target_plans/timeline/resource_usage/summary，指挥员编辑用） |
| override | Object | 否 | {…} | 指挥员修改后方案（与 structured 同构） |
| source | String | 否 | "generate" | 帧来源："generate" 新生成（大屏自动弹框）/ "override" 指挥员回写刷新（不重弹） |

#### 3.2.5 请求示例

```http
POST /api/v1/c2/coa-result HTTP/1.1
Content-Type: application/json; charset=UTF-8

{
  "situation_id": "87",
  "md": "## 处置方案\n### 总体研判\n…\n### 分目标处置\n…",
  "card": {"priority": "P0", "headline": "三目标协同逼近海上油气平台", "generated_at": "2026-11-05 14:00:00", "targets": [{"tid": "T-17"}]},
  "source": "generate"
}
```

#### 3.2.6 响应参数

同 API-001（data.ok / data.seq）。

#### 3.2.7 响应示例

```json
{ "code": 0, "message": "success", "data": { "ok": true, "seq": 1025 } }
```

失败示例（md 与 error 同给/都缺，422）：

```json
{ "code": 40001, "message": "参数校验失败：body md 与 error 必须二选一", "data": null }
```

#### 3.2.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 40001 | 参数校验失败 | md/error 必须恰给其一；situation_id 缺失 |

### 3.3 API-003 复盘简报推送

#### 3.3.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 复盘简报推送 |
| 接口描述 | 任务终结后智能体平台向指控平台回推复盘简报帧（任务执行报告）；指控大屏轮询后弹简报模态框。同 situation_id 重推覆盖 |
| 请求路径 | /api/v1/c2/report-result |
| 请求方法 | POST |
| 是否需要认证 | 否（预留） |
| 幂等性 | 是（同 situation_id 后写覆盖） |
| 频率限制 | 无硬限制 |

#### 3.3.2 路径参数 / 3.3.3 查询参数

无。

#### 3.3.4 请求体

| 参数名 | 类型 | 必填 | 示例值 | 说明 |
|---|---|---|---|---|
| situation_id | String | 是 | "87" | 态势编号 |
| md | String | 否 | "## 任务简报\n…" | 简报正文 Markdown（五节：任务概况/处置方案回顾/执行过程纪实/处置成效评估/经验与改进建议）。**与 error 二选一** |
| error | String | 否 | "简报生成失败" | 失败文案。**与 md 二选一** |
| card | Object | 否 | {…} | 关联态势卡摘要（同 API-002 card） |
| source | String | 否 | "generate" | 帧来源（当前恒 "generate"，自动弹简报模态框） |

#### 3.3.5 请求示例

```http
POST /api/v1/c2/report-result HTTP/1.1
Content-Type: application/json; charset=UTF-8

{ "situation_id": "87", "md": "## 任务简报\n### 一、任务概况\n…", "source": "generate" }
```

#### 3.3.6 响应参数 / 3.3.7 响应示例

同 API-001（data.ok / data.seq）。

#### 3.3.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 40001 | 参数校验失败 | md/error 必须恰给其一；situation_id 缺失 |

### 3.4 API-004 想定上下文获取

#### 3.4.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 想定上下文获取 |
| 接口描述 | 获取全局想定上下文（坐标系、防护要地、边境基线、管控区域）。想定真相源在智能体平台侧，指控平台/算子启动时拉取 |
| 请求路径 | /api/v1/c2/scenario |
| 请求方法 | GET |
| 是否需要认证 | 否（预留） |
| 幂等性 | 是（纯读） |
| 频率限制 | 无硬限制（建议进程级缓存，版本不变不重拉） |

#### 3.4.2 路径参数 / 3.4.3 查询参数 / 3.4.4 请求体

无 / 无 / 无。

#### 3.4.5 请求示例

```http
GET /api/v1/c2/scenario HTTP/1.1
```

#### 3.4.6 响应参数

| 字段名 | 类型 | 说明 |
|---|---|---|
| code / message | — | 信封公共字段 |
| data.version | String | 想定版本号（如 "2026.11.05-1"，内容变更时人工递增） |
| data.data.center | Array&lt;Number&gt; | 坐标系原点 [x, y]（km），以指挥所 (121.62, 31.20) 为原点、x 东 y 北 |
| data.data.assets | Array | 防护要地列表：name（全局唯一）/ x / y / importance（0~1 战略重要度）/ alert_radius（警戒触发半径 km） |
| data.data.border | Array&lt;Array&lt;Number&gt;&gt; | 边境线/领海基线折线点集 [[x,y],…]（≥2 点） |
| data.data.zones | Array | 管控区域列表：name / kind（6 枚举）+ 圆形（center [x,y] + radius）或带状（baseline 折线 + band_width）二选一。kind：early_warning 预警圈 / identification 识别区 / alert 警戒区（圆形）；territorial_sea 领海 / contiguous_zone 毗连区 / eez 专属经济区（带状） |
| data.data.name | String | 想定名称 |
| data.data.enemy_side | String | 敌方威胁来向：north / south |
| data.data.border_label | String | 基线/国界名称 |

#### 3.4.7 响应示例

```json
{
  "code": 0, "message": "success",
  "data": {
    "version": "2026.11.05-1",
    "data": {
      "center": [0.0, 0.0],
      "assets": [
        {"name": "值班警戒锚地", "x": -8.0, "y": 5.0, "importance": 0.9, "alert_radius": 25.0},
        {"name": "海上油气平台", "x": 15.0, "y": 10.0, "importance": 0.8, "alert_radius": 20.0}
      ],
      "border": [[0.0, 30.0], [20.0, 28.0], [40.0, 25.0]],
      "zones": [
        {"name": "预警观察圈", "kind": "early_warning", "center": [0.0, 0.0], "radius": 60.0},
        {"name": "领海禁航带", "kind": "territorial_sea", "baseline": [[0,30],[40,25]], "band_width": 12.0}
      ],
      "name": "LLM 算子想定", "enemy_side": "north", "border_label": "边境线（敌侧）"
    }
  }
}
```

#### 3.4.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 50001 | 服务器内部错误 | 罕见；稍后重试 |

### 3.5 API-005 知识库获取

#### 3.5.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 知识库获取 |
| 接口描述 | 获取防御知识库（装备实体、能力规格、特征消减规则、意图处置策略）。真相源在智能体平台侧，每次实时返回最新版 |
| 请求路径 | /api/v1/c2/knowledge |
| 请求方法 | GET |
| 是否需要认证 | 否（预留） |
| 幂等性 | 是（纯读） |
| 频率限制 | 无硬限制（每次方案生成前拉取） |

#### 3.5.2 路径参数 / 3.5.3 查询参数 / 3.5.4 请求体

无 / 无 / 无。

#### 3.5.5 请求示例

```http
GET /api/v1/c2/knowledge HTTP/1.1
```

#### 3.5.6 响应参数

| 字段名 | 类型 | 说明 |
|---|---|---|
| code / message | — | 信封公共字段 |
| data.version | String | 知识库版本号 |
| data.data.units | Array | 我方防御装备：uid（唯一编号）/ name / kind（hard 硬杀伤 / soft 软杀伤）/ domain（air / surface）/ asset（驻扎要地名，坐标经 scenario.assets 匹配）/ capabilities[]（能力名列表，引用 capabilities 字典键）/ range_km（作战半径）/ reaction_s（反应时间）/ intercept_speed_mps（拦截速度）/ magazine（弹药库存，-1 不限）/ simultaneous（同时交战通道数 ≥1） |
| data.data.capabilities | Object | 能力规格字典 {能力名: {label 中文标签, engages[] 适配目标类型, pk 基准单发概率(0~1], soft 是否软杀伤, layer 防御层级 0 软杀伤先导/1 远程/2 中程/3 末端}} |
| data.data.feature_rules | Object | 特征消减规则 {判定键: {label 中文标签, degrade {能力名: 衰减系数 (0,1]}}。判定键 5 种：超低空突防/低空掠海/蛇形机动/高速突防/隐身目标 |
| data.data.intent_policies | Object | 意图处置策略 {意图名: {intercept 允许硬拦截, soft 实施软杀伤, monitor 跟踪监视, note 策略说明}}（8 类意图） |

#### 3.5.7 响应示例

```json
{
  "code": 0, "message": "success",
  "data": {
    "version": "2026.11.05-1",
    "data": {
      "units": [
        {"uid": "UNIT-CG-01", "name": "海警执法艇", "kind": "hard", "domain": "surface",
         "asset": "值班警戒锚地", "capabilities": ["舰载拦截"], "range_km": 40.0,
         "reaction_s": 30.0, "intercept_speed_mps": 15.0, "magazine": -1, "simultaneous": 2}
      ],
      "capabilities": {
        "舰载拦截": {"label": "舰载硬拦截", "engages": ["fast_boat"], "pk": 0.75, "soft": false, "layer": 2}
      },
      "feature_rules": {
        "蛇形机动": {"label": "蛇形机动", "degrade": {"舰载拦截": 0.7}}
      },
      "intent_policies": {
        "挑衅试探": {"intercept": true, "soft": true, "monitor": true, "note": "先通告驱离，升级则拦截"}
      }
    }
  }
}
```

#### 3.5.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 50001 | 服务器内部错误 | 罕见；稍后重试 |

## 4 无人协同接口

预留（本期无）。

## 5 算子接口

预留（算子服务接口独立成册，见 operator 侧文档）。

## 6 智能体接口

### 6.1 API-006 多目标航迹点推送

#### 6.1.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 多目标航迹点推送 |
| 接口描述 | 指控平台向智能体平台推送多目标增量航迹事件流（每目标每秒一条）。智能体平台时间窗累积后驱动意图研判/威胁评估/态势综合与方案生成。**未知字段拒绝（严格契约）** |
| 请求路径 | /api/v1/agent/tracks/publish |
| 请求方法 | POST |
| 是否需要认证 | 否（预留） |
| 幂等性 | 否（重复推送重复入窗，按时间戳去重累积） |
| 频率限制 | 无硬限流；建议 1Hz 节拍、单批 ≤200 目标 |

#### 6.1.2 路径参数 / 6.1.3 查询参数

无。

#### 6.1.4 请求体

| 参数名 | 类型 | 必填 | 示例值 | 说明 |
|---|---|---|---|---|
| batch_timestamp | Integer | 是 | 1762400000 | 批次 UTC 时间戳（秒） |
| targets | Array | 是（可空） | 见 6.1.5 | 目标增量航迹项列表（≤200 条，空数组返回 accepted=0） |
| targets[].timestamp | Integer | 是 | 1762400000 | 该观测点 UTC 时间戳（秒） |
| targets[].target_id | String | 是 | "T-17" | 目标唯一标识（1~64 字符） |
| targets[].name | String | 是 | "不明武装快艇" | 目标名称/型号（1~128 字符） |
| targets[].type | String | 是 | "fast_boat" | 目标类型代码（1~64 字符，方案生成装备适配匹配键） |
| targets[].iff | String | 否 | "hostile" | 敌我识别：friendly / hostile / unknown（默认 unknown）。friendly 目标按契约正常接收，但订阅端入窗前整点丢弃（不参与意图/威胁/态势研判等后续流程），推送方无需过滤 |
| targets[].rcs | Number | 是 | 5.5 | 雷达散射截面积 m²（>0） |
| targets[].position | Object | 是 | {"x":12.4,"y":8.1,"lon":121.76,"lat":31.27,"alt":80} | 位置：x/y 局部笛卡尔 km（指挥所为原点、x 东 y 北）；lon/lat 经纬度（±180/±90）；alt 高度 m（水面 0、空中正、潜艇负，默认 0） |
| targets[].motion | Object | 是 | {"speed":18.5,"heading":225} | 运动：speed 对地航速 m/s（≥0）；heading 对地航向 0~360°（北 0° 顺时针） |
| targets[].domain | String | 否 | "vessel" | 作战域：air / vessel（默认 vessel） |

#### 6.1.5 请求示例

```http
POST /api/v1/agent/tracks/publish HTTP/1.1
Content-Type: application/json; charset=UTF-8

{
  "batch_timestamp": 1762400000,
  "targets": [
    {
      "timestamp": 1762400000,
      "target_id": "T-17",
      "name": "不明武装快艇",
      "type": "fast_boat",
      "iff": "hostile",
      "rcs": 5.5,
      "position": {"x": 12.4, "y": 8.1, "lon": 121.76, "lat": 31.27, "alt": 0},
      "motion": {"speed": 18.5, "heading": 225},
      "domain": "vessel"
    }
  ]
}
```

#### 6.1.6 响应参数

| 字段名 | 类型 | 说明 |
|---|---|---|
| code / message | — | 信封公共字段 |
| data.accepted | Integer | 接受的目标条数（空批为 0） |
| data.subscribers | Integer | 当前订阅该航迹流的消费者数（0 表示无活跃研判实例） |

#### 6.1.7 响应示例

```json
{ "code": 0, "message": "success", "data": { "accepted": 1, "subscribers": 1 } }
```

失败示例（超 200 条，413）：

```json
{ "code": 41301, "message": "单批航迹目标超上限 200（当前 201）", "data": null }
```

#### 6.1.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 40001 | 参数校验失败 | 字段缺失/类型错误/未知字段（严格契约 extra=forbid）/越界 |
| 41301 | 单批超上限 | 单批 ≤200 目标，拆批重发 |

### 6.2 API-007 处置方案生成请求

#### 6.2.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 处置方案生成请求 |
| 接口描述 | 请求智能体平台为指定态势生成处置方案。**异步派发**：接口立即返回，方案经「API-002 处置方案推送」帧回流 |
| 请求路径 | /api/v1/agent/situation/coa-request |
| 请求方法 | POST |
| 是否需要认证 | 否（预留） |
| 幂等性 | 是（同态势生成中时后续请求直返，不重复派发） |
| 频率限制 | 无硬限制（单态势并发生成去重） |

#### 6.2.2 路径参数 / 6.2.3 查询参数

无。

#### 6.2.4 请求体

| 参数名 | 类型 | 必填 | 示例值 | 说明 |
|---|---|---|---|---|
| situation_id | String | 是 | "87" | 态势编号（1~16 字符，纯数字字符串；空白串 422） |
| suggestion | String | 否 | "优先驱离，避免升级" | 值班员人工处置指令（≤500 字，超出截断；方案全局行动中采纳体现） |
| constraints | String | 否 | "不得使用硬杀伤武器" | 值班员人工处置约束（≤300 字，超出截断；方案处置约束段完整体现、必须遵守） |

#### 6.2.5 请求示例

```http
POST /api/v1/agent/situation/coa-request HTTP/1.1
Content-Type: application/json; charset=UTF-8

{ "situation_id": "87", "suggestion": "优先通告驱离", "constraints": "弹药存量减半" }
```

#### 6.2.6 响应参数

| 字段名 | 类型 | 说明 |
|---|---|---|
| code / message | — | 信封公共字段 |
| data.dispatched | Boolean | 是否已受理派发（恒 true） |
| data.situation_id | String | 回显态势编号 |

#### 6.2.7 响应示例

```json
{ "code": 0, "message": "success", "data": { "dispatched": true, "situation_id": "87" } }
```

#### 6.2.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 40001 | 参数校验失败 | situation_id 缺失/空白/超长 |

### 6.3 API-008 任务结束通知

#### 6.3.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 任务结束通知 |
| 接口描述 | 通知智能体平台该态势关联处置任务已执行完毕。**异步派发**：复盘简报经「API-003 复盘简报推送」帧回流；重复终结请求静默去重（恒返 dispatched） |
| 请求路径 | /api/v1/agent/situation/task-complete |
| 请求方法 | GET |
| 是否需要认证 | 否（预留） |
| 幂等性 | 是（简报生成中重复请求二次静默跳过） |
| 频率限制 | 无硬限制 |

#### 6.3.2 路径参数

无。

#### 6.3.3 查询参数

| 参数名 | 类型 | 必填 | 示例值 | 说明 |
|---|---|---|---|---|
| situation_id | String | 是 | 87 | 态势编号（1~16 字符；空白串 422） |

#### 6.3.4 请求体

无。

#### 6.3.5 请求示例

```http
GET /api/v1/agent/situation/task-complete?situation_id=87 HTTP/1.1
```

#### 6.3.6 响应参数

| 字段名 | 类型 | 说明 |
|---|---|---|
| code / message | — | 信封公共字段 |
| data.dispatched | Boolean | 是否已受理派发（恒 true） |
| data.situation_id | String | 回显态势编号 |

#### 6.3.7 响应示例

```json
{ "code": 0, "message": "success", "data": { "dispatched": true, "situation_id": "87" } }
```

失败示例（态势不存在，404）：

```json
{ "code": 40401, "message": "态势记录不存在或已过期", "data": null }
```

#### 6.3.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 40001 | 参数校验失败 | situation_id 缺失/空白 |
| 40002 | 业务拒绝 | 「该态势尚无处置方案，不能终结」——先生成方案（API-007） |
| 40401 | 态势不存在或已过期 | 检查 situation_id |
| 50001 | 服务器内部错误 | 态势记录查询失败，稍后重试 |

### 6.4 API-009 专家处置方案合理性评审

#### 6.4.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 专家处置方案合理性评审 |
| 接口描述 | 专家针对该态势实际下发的处置指令（指挥员修改版优先）逐目标评合理性，不合理时给结构化调整意见（建议战术/战术说明/装备执行建议），整包落库。同态势重复提交后写覆盖 |
| 请求路径 | /api/v1/agent/situation/report-review |
| 请求方法 | POST |
| 是否需要认证 | 否（预留） |
| 幂等性 | 是（同态势后写覆盖） |
| 频率限制 | 无硬限制 |

#### 6.4.2 路径参数 / 6.4.3 查询参数

无。

#### 6.4.4 请求体

| 参数名 | 类型 | 必填 | 示例值 | 说明 |
|---|---|---|---|---|
| situation_id | String | 是 | "87" | 态势编号（1~16 字符；空白串 422） |
| score | Integer | 是 | 4 | 处置方案合理性总分 1~5（5 最高） |
| target_reviews | Array&lt;Object&gt; | 否 | 见示例 | 逐目标评审（targets 须 ⊆ 实际下发方案目标） |
| target_reviews[].tid | String | 是 | "T-17" | 目标编号（不在方案中 422；重复 422） |
| target_reviews[].verdict | String | 是 | "unreasonable" | 合理性判定：reasonable / unreasonable |
| target_reviews[].tactic_suggestion_ids | Array&lt;String&gt; | 否 | ["T04","T06"] | 建议改用战术 id（≤3，必须在战术库 T01~T12） |
| target_reviews[].tactic_note | String | 否 | "应改为先封堵后警告" | 战术调整说明（≤500 字） |
| target_reviews[].equipment_note | String | 否 | "无人机提前前出侦察" | 装备执行建议（≤500 字） |
| comment | String | 否 | "方案总体合理" | 总评（≤1000 字） |

校验铁律：verdict=unreasonable 时三类调整意见至少一项非空（422）；请求体 extra=forbid，未声明字段（如旧版 annotations）一律 422。

#### 6.4.5 请求示例

```http
POST /api/v1/agent/situation/report-review HTTP/1.1
Content-Type: application/json; charset=UTF-8

{
  "situation_id": "87",
  "score": 4,
  "target_reviews": [
    { "tid": "T-17", "verdict": "unreasonable", "tactic_suggestion_ids": ["T04", "T06"],
      "tactic_note": "拦截时机偏晚，应先封堵航线再警告", "equipment_note": "无人机提前 60s 前出侦察" },
    { "tid": "T-01", "verdict": "reasonable" }
  ],
  "comment": "总体及时，T-17 处置梯次需调整"
}
```

#### 6.4.6 响应参数

| 字段名 | 类型 | 说明 |
|---|---|---|
| code / message | — | 信封公共字段 |
| data.saved | Boolean | 是否已保存落库 |
| data.situation_id | String | 回显态势编号 |

#### 6.4.7 响应示例

```json
{ "code": 0, "message": "success", "data": { "saved": true, "situation_id": "87" } }
```

#### 6.4.8 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 40001 | 参数校验失败 | score 越界（1~5）/ verdict 非法 / 建议战术不在库 / 不合理未给意见 / tid 重复或不在方案中 / 未声明字段 |
| 40002 | 业务规则不满足 | 该态势尚无处置方案，不能评审 |
| 40401 | 态势不存在或已过期 | 检查 situation_id |
| 50001 | 评审保存失败 | 评审不可丢，稍后重试 |

### 6.5 API-010 处置方案与评审回读

#### 6.5.1 基本信息

| 项目 | 内容 |
|---|---|
| 接口名称 | 处置方案与评审回读 |
| 接口描述 | 按态势编号回读处置指令与专家评审（MySQL 真相源）；评审界面刷新/回看的数据源。展示方案取 override ?? structured（实际下发版） |
| 请求路径 | /api/v1/agent/situation/{sid}/coa |
| 请求方法 | GET |
| 是否需要认证 | 否（预留） |
| 幂等性 | 是（只读） |
| 频率限制 | 无硬限制 |

#### 6.5.2 路径参数

| 参数名 | 类型 | 必填 | 示例值 | 说明 |
|---|---|---|---|---|
| sid | String | 是 | 87 | 态势编号（空白串 422） |

#### 6.5.3 查询参数

无。

#### 6.5.4 响应参数

| 字段名 | 类型 | 说明 |
|---|---|---|
| code / message | — | 信封公共字段 |
| data.situation_id | String | 态势编号 |
| data.structured | Object \| null | 智能体生成版处置指令（targets-only；无方案时 null） |
| data.override | Object \| null | 指挥员修改版（未修改过为 null） |
| data.expert_review | Object \| null | 已提交的专家评审（未评审为 null） |

#### 6.5.5 响应示例

```json
{ "code": 0, "message": "success", "data": {
  "situation_id": "87",
  "structured": { "situation_id": "87", "targets": [ { "tid": "T-17", "tactic_ids": ["T01", "T02"], "tactics": "红外广域搜索确认+…", "actions": [], "soft_kills": [], "intercept_layers": [] } ] },
  "override": null,
  "expert_review": { "score": 4, "target_reviews": [ { "tid": "T-17", "verdict": "unreasonable", "tactic_suggestion_ids": ["T04"], "tactic_note": "先封堵", "equipment_note": "" } ], "comment": "", "reviewer_tenant_id": null, "reviewer_user_id": null }
} }
```

#### 6.5.6 接口错误码

| code | 含义 | 说明 / 处理建议 |
|---|---|---|
| 40401 | 态势不存在或已过期 | 检查 sid |
| 50001 | 态势记录查询失败 | 稍后重试 |
