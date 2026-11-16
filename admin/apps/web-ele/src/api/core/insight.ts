import type { SimulationApi } from './simulation';

import { requestClient } from '#/api/request';

/**
 * 智能体分析透视 API（AGENT INSIGHT 大屏，views/home/）。
 *
 * 数据面架构：backend 单一聚合端点 ``GET /v1/agent/insight/overview``
 * 汇总大屏全部数据（态势快照 + 算子调用审计），admin 1s 周期调用这一个
 * 接口——接口返回哪些字段前端就显示哪些（字段缺席即空态），后续窗口
 * 业务的数据也并入该响应扩展。
 *
 * 路径相对 requestClient 的 baseURL（/api），最终 URL 为
 * /api/v1/agent/insight/overview（vite proxy '^/api/v1' 不重写直连 backend
 * :8000）；统一信封由 request.ts 拦截器解包；鉴权由拦截器注入 access
 * token（401 自动走刷新链）。
 */
export namespace InsightApi {
  /** 贝叶斯意图结果（operator assess_intent 输出；target_summaries[].intent 同构） */
  export interface IntentResult {
    /** 待定判据命中（置信<0.30 / 裕度<0.07 / m(Θ)>0.40 任一） */
    ambiguous?: boolean;
    /** 8 类意图概率分布（键和=1；ambiguous 时仍正常输出可照画信念条） */
    betp?: Record<string, number>;
    /** 置信度 [0,1] */
    confidence?: number;
    /** E2~E6 逐次 Dempster 融合冲突因子 K（长度 5） */
    conflicts?: number[];
    /** 六证据 BPA 明细（键固定 6 个中文，见 EVIDENCE_KEYS） */
    evidence?: Record<string, Array<{ mass: number; propositions: string[] }>>;
    /** 主次概率裕度 */
    margin?: number;
    /** 主意图枚举（8 类） */
    primary_intent?: string;
    /** 中文标签；ambiguous=true 时恒为「意图待定」 */
    primary_label?: string;
    /** m(Θ) 全集不确定度 */
    uncertainty?: number;
    [key: string]: any;
  }

  /** 威胁评估结果（operator evaluate_threat 输出） */
  export interface ThreatResult {
    /** 因子得分明细（中文键即 label：目标能力/意图威胁/时空紧迫/要地价值，各 [0,1]） */
    criteria?: Record<string, number>;
    level_label?: string;
    /** 首要受威胁要地名 */
    primary_asset?: string;
    /** 综合威胁指数 [0,1] */
    threat_index?: number;
    /** 四级：low/moderate/high/severe（阈值 0.32/0.55/0.75） */
    threat_level?: string;
    [key: string]: any;
  }

  /** 特征摘要（W3 关键字段行 + 海图补充信息） */
  export interface FeaturesSummary {
    altitude_km?: number;
    bearing_from_center?: number;
    border_dist_mean_km?: number;
    border_parallel?: boolean;
    domain?: string;
    heading_deg?: number;
    maneuver?: Record<string, any>;
    position_km?: { x: number; y: number };
    /** 主责要地（含 CPA/TCPA 与是否接近中） */
    primary_asset?: {
      closing?: boolean;
      cpa_km?: number;
      name?: string;
      range_km?: number;
      tcpa_s?: number;
    };
    speed_kmh?: number;
    zone?: string;
    [key: string]: any;
  }

  /** W2/W3 研判结果明细（正路时随卡片；算子降级时 synthesis 无此键） */
  export interface TargetSummary {
    alerts?: string[];
    features_summary?: FeaturesSummary;
    iff?: string;
    intent?: IntentResult;
    name?: string;
    target_tid?: string;
    threat?: ThreatResult;
    tid: string;
    type?: string;
    type_label?: string;
    [key: string]: any;
  }

  /** 算子调用审计摘要（W7 流水行） */
  export interface OperatorLogItem {
    duration_ms?: number;
    error?: null | string;
    ok?: boolean;
    /** 接口短名（span interface）：算子 4 个 + c2 推送/拉取 6 个 */
    operator?: string;
    /** span id（全局单调，最新在前） */
    seq?: number;
    /** 北京时区 ISO */
    ts?: string;
    /** 单目标算子的目标 id；链路级接口（态势综合/c2 推拉）为 null */
    tid?: null | string;
  }

  /** 算子调用审计节 */
  export interface OperatorLog {
    items?: OperatorLogItem[];
  }

  /** 航迹窗口目标（track_registry 每目标最新点；目标队列/矩阵/W1 行身份基座） */
  export interface WindowTarget {
    domain?: string;
    /** unknown|hostile（friendly 已在 subscriber 入窗前过滤） */
    iff?: string;
    /** 水上/空中最新运动 */
    motion?: { heading?: number; speed?: number };
    name?: string;
    position?: { alt?: number; lat?: number; lon?: number; x?: number; y?: number };
    tid: string;
    timestamp?: number;
    type?: string;
  }

  /** 意图研判算子 span 输出（按目标索引；契约同 target_summaries[].intent 源头） */
  export interface IntentSpanOut {
    features_summary?: FeaturesSummary;
    intent?: IntentResult;
    name?: string;
    tid: string;
  }

  /** 威胁评估算子 span 输出（按目标索引；无 features_summary——特征提取属意图算子） */
  export interface ThreatSpanOut {
    name?: string;
    threat?: ThreatResult;
    tid: string;
  }

  /** 研判轮 span 摘要（W1 任务流水/矩阵/统计条数据源） */
  export interface RoundSpan {
    agent?: string;
    duration_ms?: null | number;
    interface?: string;
    name?: string;
    ok?: boolean;
    output_summary?: null | string;
    stage_no?: number;
    target_id?: null | string;
    ts?: string;
  }

  /** 最新一轮研判全景（GET /overview pipeline 节；null=尚无研判轮） */
  export interface PipelineRound {
    /** 海防智能体 AI 文案（headline+synthesis_text；失败轮为 null） */
    agent_card?: null | { headline?: string; synthesis_text?: string };
    intents?: Record<string, IntentSpanOut>;
    /** 本轮全部 span 摘要（id 升序） */
    spans?: RoundSpan[];
    /** 轮完成时刻（max ts，北京 ISO） */
    round_ts?: null | string;
    threats?: Record<string, ThreatSpanOut>;
    trace_id?: string;
  }

  /** 研判播报流行（maritime_agent span 摘要；output_summary=headline） */
  export interface BroadcastItem {
    duration_ms?: null | number;
    interface?: string;
    ok?: boolean;
    output_summary?: null | string;
    ts?: string;
  }

  /** 按需任务行（coa_agent/report_agent 散 span 摘要） */
  export interface DemandTask {
    duration_ms?: null | number;
    interface?: string;
    ok?: boolean;
    output_summary?: null | string;
    ts?: string;
  }

  /** W1 主控调度摘要节（GET /overview supervisor 节） */
  export interface SupervisorDigest {
    broadcasts?: BroadcastItem[];
    demand_tasks?: DemandTask[];
  }

  /** GET /overview 聚合响应（admin 大屏唯一数据入口） */
  export interface InsightOverviewResp {
    /** 最新态势卡（综合态势数据源；null=尚未推送） */
    card: null | SimulationApi.SituationCard;
    operator_log?: OperatorLog;
    /** 最新一轮研判全景（W2/W3/矩阵/W1 数据源；null=等待研判数据） */
    pipeline?: null | PipelineRound;
    /** 剧本心跳 */
    running?: boolean;
    /** W1 主控调度摘要（播报流 + 按需任务） */
    supervisor?: SupervisorDigest;
    /** 聚合时刻（北京 ISO） */
    ts?: string;
    /** 航迹快照（海图数据源，与 card 无关的独立数据面） */
    tracks?: SimulationApi.TrackPoint[];
    tick?: number;
    /** 航迹窗口目标（目标队列/矩阵/W1 行身份基座） */
    window_targets?: WindowTarget[];
  }
}

/**
 * 拉取大屏聚合快照（每拍唯一请求）。
 *
 * @param signal 组件卸载中断
 */
export async function fetchInsightOverview(signal?: AbortSignal) {
  return requestClient.get<InsightApi.InsightOverviewResp>(
    '/v1/agent/insight/overview',
    { signal },
  );
}

export namespace InsightApi {
  /** 海防管控区域（kind 决定几何形态：圆 center+radius / 带 baseline+band_width） */
  export interface ScenarioZone {
    /** 带状区域基准线折线点集（带 kind 必有） */
    baseline?: number[][];
    /** 带状缓冲带宽 km（带 kind 必有） */
    band_width?: number;
    /** 圆心 [x, y] km（圆 kind 必有） */
    center?: number[];
    /** early_warning|identification|alert|territorial_sea|contiguous_zone|eez */
    kind?: string;
    /** 区域名称（海图标签） */
    name?: string;
    /** 圆半径 km（圆 kind 必有） */
    radius?: number;
    [key: string]: any;
  }

  /** GET /api/v1/c2/scenario 想定上下文（海图 zones/border 数据源；静态，启动期一次） */
  export interface C2Scenario {
    /** 防护要地（name 全局唯一） */
    assets?: Array<{ alert_radius?: number; importance?: number; name?: string; x?: number; y?: number }>;
    /** 边境线/领海基线折线 [[x, y], ...] km */
    border?: number[][];
    /** 基线名称（海图图例） */
    border_label?: string;
    /** 坐标系原点 km */
    center?: number[];
    enemy_side?: string;
    name?: string;
    zones?: ScenarioZone[];
    [key: string]: any;
  }

  /** scenario 端点响应体（信封解包后） */
  export interface C2ScenarioResp {
    data?: C2Scenario;
    version?: string;
  }
}

/**
 * 拉取海防想定（免鉴权分发端点，响应经信封拦截器解包）。
 * 想定为静态数据——启动期一次拉取，失败由调用方降级（海图不画海域照常渲染）。
 */
export async function fetchC2Scenario(signal?: AbortSignal) {
  return requestClient.get<InsightApi.C2ScenarioResp>('/v1/c2/scenario', {
    signal,
  });
}

export namespace InsightApi {
  /** L1 链路摘要（GET /traces 列表行：每 trace_id 聚合） */
  export interface TraceSummary {
    ended_at?: null | string;
    fail_count?: number;
    input_summary?: null | string;
    ok?: boolean;
    output_summary?: null | string;
    root_interface?: null | string;
    root_name?: null | string;
    span_count?: number;
    /** 覆盖的业务阶段号集合（1~6，升序） */
    stages?: number[];
    started_at?: null | string;
    task_id?: null | string;
    trace_id: string;
  }

  /** L1 span 列表行（GET /traces/{id}/spans；payload 按需另查详情） */
  export interface TraceSpan {
    agent?: string;
    duration_ms?: null | number;
    error?: null | string;
    id: number;
    input_summary?: null | string;
    interface?: string;
    name?: string;
    ok?: boolean;
    output_summary?: null | string;
    stage_no?: number;
    target_id?: null | string;
    task_id?: null | string;
    ts?: string;
  }

  /** L1 单 span 详情（GET /spans/{id}；payload 为 request/response/attributes 原文） */
  export interface SpanDetail extends TraceSpan {
    payload?: null | Record<string, any>;
    trace_id?: null | string;
  }
}

/**
 * L1 Trace 最近链路列表（打开 overlay 拉 + 5s 轻量轮询刷新）。
 */
export async function fetchInsightTraces(
  limit = 20,
  signal?: AbortSignal,
) {
  return requestClient.get<{ items: InsightApi.TraceSummary[] }>(
    '/v1/agent/insight/traces',
    { params: { limit }, signal },
  );
}

/** L1 单链路全部 span（stage/target 分组由前端做） */
export async function fetchTraceSpans(traceId: string, signal?: AbortSignal) {
  return requestClient.get<{ items: InsightApi.TraceSpan[] }>(
    `/v1/agent/insight/traces/${encodeURIComponent(traceId)}/spans`,
    { signal },
  );
}

/** L1 单 span 详情（含 payload_json 原文） */
export async function fetchSpanDetail(spanId: number, signal?: AbortSignal) {
  return requestClient.get<InsightApi.SpanDetail>(
    `/v1/agent/insight/spans/${spanId}`,
    { signal },
  );
}
