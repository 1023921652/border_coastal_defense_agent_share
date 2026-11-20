# operator——边海防算子服务（:8005）

模拟「外部系统提供的 HTTP 算子」的独立 FastAPI 服务（算子接口规范 V1.0 契约）。
backend 只通过 HTTP 调用，**不 import 本项目任何代码**（真实跨系统边界）。

## 端点

| 端点 | 方法 | 语义 |
|---|---|---|
| `/api/v1/operators` | GET | 算子清单（name/path/method/description） |
| `/api/v1/health` | GET | `{"status":"ok"}`（旧 `/health` 保留带 model 字段） |
| `/api/v1/operators/assess_intent` | POST | 意图研判：E1~E6 证据 BPA + Dempster 逐级融合 + BetP 决策 |
| `/api/v1/operators/evaluate_threat` | POST | 威胁评估：AHP 准则权重 + 梯形隶属度模糊综合评判 |
| `/api/v1/operators/assess_situation` | POST | 态势生成：多目标聚合 + 主攻方向聚类 + 分级告警 |
| `/api/v1/operators/generate_defense_plan` | POST | 方案生成：包线进入时序 + 软硬杀伤分层梯次分配 |

统一错误体 `{"error":{code,message,operator}}`：400 `INVALID_JSON`/`MISSING_FIELD`/
`INVALID_ENUM`/`INVALID_VALUE`（替换 FastAPI 默认 422）、404 `OPERATOR_NOT_FOUND`、
405 `METHOD_NOT_ALLOWED`、413 `PAYLOAD_TOO_LARGE`（10MB）、500 `INTERNAL_ERROR`。

想定（scenario）与知识库三级加载：knowledge **请求直传** > **knowledgeDir 目录**
（`units.json` + `tactics.json`）> **内置库 `data/knowledge/`**（与真相源同构的
静态导出副本）。真相源在 backend（`app/c2/knowledge.py`，经
`GET /api/v1/c2/scenario|knowledge` 分发）。

## 单位与坐标（V1.0）

- **坐标一律经纬度（度）**：longitude ±180 / latitude ±90；内部经 equirectangular
  投影转局部 km 平面（原点 = assets 全部多边形顶点质心；`kx=111.32·cos(lat0)`、
  `ky=110.574`），出口反转回经纬度——内核几何 km 制零改动
- track 点 `{t(s 升序), longitude(度), latitude(度), altitude(m), speed(m/s)}`；
  出参 speed m/s、altitude m、距离类（range/cpa/borderDistMean/distance）单位 **m**
- 方位角罗盘制（北 0°、东 90°顺时针），文字十六方位格式「北(2°)」「东南(143°)」
- 一般浮点 round 4 位；position（经纬度度）round 3 位；距离类（m）round 1 位；
  Infinity/NaN → null
- 目标主键 **uuid**（name 已删）；请求/响应全 camelCase

## 关键枚举

- **type 2 种**（域由 type 硬表判定）：uav（air 无人机）/ boat（surface 舏）。
  **域别影响证据规则与紧迫度尺度**
- **意图 8 类**：normal_transit 正常通行 / patrol 巡察巡逻 / recon 观察侦察 /
  approach 接近进入 / shadowing 跟踪监视 / evading 规避逃逸 / suspicious 可疑活动 /
  confrontation 对抗活动
- **威胁 4 级**（左闭右开）：<0.32 low 低 / [0.32,0.55) moderate 一般 /
  [0.55,0.75) high 重要 / ≥0.75 severe 严重
- **zones kind 6 种**（几何统一多边形 `zonesCoordinates` ≥3 顶点，ray-casting 判定）：
  early_warning 预警区 / identification 识别区 / alert 告警圈 / territorial_sea 领海 /
  contiguous_zone 毗连区 / eez 专属经济区。重叠取最深（alert/territorial_sea ＞
  identification/contiguous_zone ＞ early_warning/eez）
- **maneuver 5 枚举**（分域中文标签，水面为航行措辞）：straight/loiter/snake/dive/erratic

## 算法速览

### 分域（air / surface）

目标域由 type 唯一决定（`TYPE_INFO` 硬表）。域别在三处生效：
E3 剖面证据规则（空中看高度剖面、水面看所处 zone kind）、C3 时空紧迫分域尺度
（空中距离档 15/30/60km·时间档 300/900/1800s，水面 5/10/20km·600/1800/3600s——
空中速度尺度大时间窗短）、告警文案（空域事件 / 海域事件）。

### 意图（E1~E6 BPA + Dempster + BetP）

六证据（`operators/intent.py`，mass 系数集中模块头常量表）：

| 证据 | 来源 | 典型命题 |
|---|---|---|
| E1 类型敌我 | type 两值 × iff 三态查表 | uav+hostile → {confrontation,approach}；boat+friendly → {normal_transit} |
| E2 逼近态势 | CPA/TCPA/closing + enemySide 向心修正 | 逼近 → {approach,confrontation}；远离 → {evading,normal_transit} |
| E3 高度/海域剖面 | **分域**：air 高度剖面 / surface zone kind | 低空 → {approach,evading}；禁区 → {approach,confrontation} |
| E4 机动模式 | maneuver 枚举直判 | loiter → {recon,shadowing}；snake/erratic → {suspicious,evading} |
| E5 速度剖面 | 末段运动学（近段=后段 50%） | 末段加速 → {approach,confrontation}；匀高速 → {evading,shadowing} |
| E6 边境平行 | 近段航向与 border 段夹角 + 敌我 | 平行贴近 → {shadowing,suspicious}；无关 → m(Θ)=1 |

- 融合：E1⊗E2⊗…⊗E6 逐级 Dempster 组合，记录 E2~E6 共 5 个冲突系数 K → `conflicts`
- **冲突退化**：单步 K>0.95 放弃该步融合、m(Θ) 加重（不崩、可复现）
- **BetP 决策**：`betp(A) = m(A) + m(Θ)/8`（8 类意图均摊）；输出 primaryIntent/confidence/
  margin（主−次）/uncertainty(mΘ)/ambiguous（置信<0.30 或 裕度<0.07 或 不确定>0.40，
  此时 primaryLabel=「意图待定」）

### 威胁（AHP + 模糊综合评判）

`operators/threat.py`：

- C1 目标能力（type 两值先验：uav 0.60 / boat 0.50 + rcs 隐身修正 <0.1 加 0.15、
  >10 减 0.05）/ C2 意图威胁（BetP 加权意图攻击性 ×iff 修正）/ C3 时空紧迫
  （**分域尺度**距离档+时间档+closing）/ C4 要地价值（首要要地 importance，等效
  警戒半径内直取、圈外 30km 尺度衰减——半径=要地多边形最远顶点距离）
- AHP 4×4 判断矩阵幂迭代求权（权重 (0.16,0.47,0.28,0.10)，CR=0.012<0.1）；**模块加载期
  CR 复核，≥0.1 启动抛错 fail-fast**（防常量被误改静默产出非法权重）
- 四档梯形隶属度（相邻档互补）→ 加权平均算子 M(·,⊕) → 等级质心 {0.10,0.40,0.65,0.90}
  加权和 → 线性归一 [0,1] → 四级等级（0.32/0.55/0.75 阈值）

### 态势（`operators/synthesis.py`）

- 全局定级计数规则：最高 ≥0.75 或 ≥0.55 目标数 ≥2 → severe；≥0.55 → high；
  ≥0.32 → moderate；否则 low
- 主攻方向：threat≥0.55 目标方位**加权圆统计**；合矢量模长/权和=方向一致性系数，
  ≥0.7 出单方向文本「南(181°)（方向一致性 1.00）」+ bearing；否则 60° 扇区分簇出
  「多方向威胁：东南(143°)[T5]、北(2°)[T4]」+ bearing=null
- 要地威胁映射（按各目标 primaryAsset 口径取最大）、处置优先级（指数降序、同分 TCPA 升序）
- 告警四类文案：红/橙/黄分级（≥0.75/0.55/0.32）、空域/海域事件（敌/不明进入识别区/
  告警圈/领海/毗连区）、持续监视（敌/不明沿基线平行活动）

### 方案（`operators/plan.py`）

- **包线时序**：目标速度矢量线性外推，逐候选单元解「进 range（m，内部换算 km）环时刻
  t_in」（一元二次最小非负根）；`launch = max(reaction, t_in − 飞行时间)`；装备
  interceptSpeed=0 的软能力瞬时（intercept=launch）。**目标已进包线（t_in=0）且
  reaction>0 时硬拦截不可行**（进入包线前必须发射的物理语义）
- **分层预算**：threat≥0.32 且 policy.soft → layer0 软杀伤先导；硬杀伤层数上限
  n_max = index≥0.75?3 : ≥0.55?2 : 1，打击力修正（该目标可用 Σpk≥0.85 →+1 封顶 3、
  <0.4 → 封顶 1）；第 1 层远程 → 第 2 层中程 → 第 3 层末端逐层择优（同层 pkEffective
  最高、跨层分散单元）；能力 engages 按 type 两值适配（uav-only 能力不处置 boat）
- **特征衰减**：featureRules.degrade 对 pk 乘系数（超低空突防/低空掠海/蛇形机动/
  高速突防/隐身目标，由 features 判定命中）
- **资源台账**：弹药（magazine，-1 不限）与交战通道（simultaneous）全局扣减
- intentPolicies[primaryIntent] 驱动：对抗 → 软硬分层梯次、巡察 → 仅监视不暴露火力、
  正常通行/我方 → 不分配；monitorOnly 目标 t=0 进 timeline（持续监视，不暴露火力单元）
- `cumulativePk = 1 − Π(1−pkᵢ)`（含软杀伤）；graphNodes/graphEdges 为知识图谱
  units+capabilities+assets+targets 与引用边计数（实现口径）；actions 结构化
  `PlanAction{tOffsetS,actor,actorUid,action,uuid}`

### 链式回灌

intentResult（接口 2）/ intentResults + threatResults（接口 3/4）按目标 **uuid** 回灌；
回灌目标跳过内部重复计算，**聚合结论与全内部计算一致**（测试锁定）；回灌键与 targets
不匹配的目标走内部计算（混合模式）；回灌值结构非法 → 400 INVALID_VALUE。

## 运行

```bash
cd operator
uv sync
uv run fastapi dev --port 8005
uv run pytest tests/ -q   # 81 用例（错误码矩阵/D-S 性质/分层预算/回灌一致性/投影几何）
```

- 配置：`.env`（env 变量统一 `OPERATOR_ 前缀`；仅日志级别一项）
- 铁律：四算子纯函数、无 IO、同输入同输出（可复现、可单测）；单算子响应 <10ms

## 结构

```
app/
  main.py       入口：四端点 + 清单/health + 统一异常处理器 + 413 + 分层精度出口
  config.py     pydantic-settings（OPERATOR_ 前缀）
  errors.py     OperatorHttpError（算子层业务错误）
  schemas.py    四算子契约（type 两值 / 8 意图 / 6 zone kind / knowledge 模型 / normalize_numbers）
  operators/
    features.py   投影层+公共特征（build_scene/project_track/分域/近段/maneuver/十六方位/
                  zone ray-casting/CPA-TCPA/出口反转 features_summary_from_feat）
    intent.py     E1~E6 BPA 构造 + Dempster 融合 + BetP（冲突退化）
    threat.py     AHP + 梯形隶属度模糊综合评判（CR fail-fast）
    synthesis.py  全局定级 / 主攻方向 / 要地映射 / 告警四类
    plan.py       包线时序 / 分层预算 / 资源台账 / knowledge 三级加载
data/knowledge/  内置知识库兜底（units.json + tactics.json；三级加载末位）
```
