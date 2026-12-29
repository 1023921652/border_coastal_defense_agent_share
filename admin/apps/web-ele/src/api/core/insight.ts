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

  /** 航迹窗口目标（track_registry 每目标最新点；目标队列/矩阵/W1 行身份基座；
   *  UpstreamTargetIncrement camel：经纬度/高度/速度顶层平铺（V1.0 6.1.4） */
  export interface WindowTarget {
    /** 高度 m */
    altitude?: number;
    domain?: string;
    /** unknown|hostile|friendly（友方入窗参与显示，不参与研判——前端专态占位） */
    iff?: string;
    /** 纬度（度） */
    latitude?: number;
    /** 经度（度） */
    longitude?: number;
    rcs?: number;
    /** 航速 m/s */
    speed?: number;
    /** UTC 秒 */
    t?: number;
    type?: string;
    uuid: string;
  }

  /** 目标研判历史行（situation_cards 历轮卡 targets 抽取；最新在前；意图+威胁双语义。
   *  兼任「逐目标最新研判结果」载体——卡 targets[] 扁平键与本行同构，卡源
   *  派生（useInsightFeed.lastVerdictByTid）与此处历史首条共构单一真相源） */
  export interface TargetHistoryItem {
    intentConfidence?: null | number;
    intentLabel?: null | string;
    /** 意图 BetP 分布（backend 映射中文 label，概率降序；旧卡/降级轮 null） */
    intentBetp?: null | Array<{
      /** 意图英文枚举 */
      intent: string;
      /** 中文标签 */
      label: string;
      /** 概率 0-1 */
      p: number;
    }>;
    /** 研判轮时刻（卡片 createTime，北京 ISO） */
    ts?: null | string;
    /** 威胁指数 0-1（算子失败轮卡片取降级默认 0） */
    threatIndex?: null | number;
    /** 威胁定级枚举 low/moderate/high/severe */
    threatLevel?: null | string;
    /** 威胁定级中文（低/一般/重要/严重） */
    threatLevelLabel?: null | string;
    /** AHP 威胁四准则得分（中文键 0-1，W3 雷达图；旧卡/降级轮 null） */
    threatCriteria?: null | Record<string, number>;
  }

  /** W5 行动方案并行推演节（coa_by_sid 尾部 8 帧，插入序=时间序） */
  export interface CoaFeed {
    /** 方案帧（generate=算子推演 / agent=智能体推演 / override=指挥员修改） */
    items?: SimulationApi.CoaResult[];
  }

  /** GET /overview 聚合响应（admin 大屏唯一数据入口） */
  export interface InsightOverviewResp {
    /** 最新态势卡（综合态势数据源；null=尚未推送） */
    card: null | SimulationApi.SituationCard;
    /** W5 行动方案并行推演（最近 8 帧；缺席即空态） */
    coa?: CoaFeed;
    /** W2 历史意图 / W3 历史威胁（键=目标 uuid；每目标最近 ~20 轮；缺席即空态） */
    target_history?: Record<string, TargetHistoryItem[]>;
    operator_log?: OperatorLog;
    /** 剧本心跳 */
    running?: boolean;
    /** 聚合时刻（北京 ISO） */
    ts?: string;
    /** 航迹窗口每目标最近 60 点升序（含友方；海图尾迹数据源，替换式消费；
     *  停推后随窗口 TTL 过期与目标队列同步消失） */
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
  /** 海防管控区域（V1.0 多边形形态：zonesCoordinates 顶点环 [[lon,lat],...]） */
  export interface ScenarioZone {
    /** early_warning|identification|alert|territorial_sea|contiguous_zone|eez */
    kind?: string;
    /** 区域名称（海图标签） */
    name?: string;
    /** 多边形顶点环 [[longitude, latitude], ...]（度，≥3 点） */
    zonesCoordinates?: number[][];
    [key: string]: any;
  }

  /** GET /api/v1/c2/scenario 想定上下文（海图 zones/border/assets 数据源；
   *  V1.0 经纬度契约，静态，启动期一次） */
  export interface C2Scenario {
    /** 防护要地（name 全局唯一；多边形顶点环经纬度） */
    assets?: Array<{
      assetsCoordinates?: number[][];
      importance?: number;
      name?: string;
    }>;
    /** 领海基线折线 [[longitude, latitude], ...]（度） */
    border?: number[][];
    /** 基线名称（海图图例） */
    borderLabel?: string;
    /** 敌方方向（north|south） */
    enemySide?: string;
    name?: string;
    zones?: ScenarioZone[];
    [key: string]: any;
  }
}

/**
 * 真实指控格式兼容：多边形字段三层 JSON 字符串 "[[[lon,lat],...]]"
 * → 剥集合层成 [[lon,lat],...]；null → []；已是数组（模拟件旧格式）
 * 幂等直传；解析失败返 []（海图跳过该层照常渲染，不抛）。
 *
 * 与 backend ``app/c2/client.py::_parse_polygon_value`` 互为镜像——
 * scenario 多边形格式演进两侧须同步改。
 */
function parsePolygonCoords(v: unknown): number[][] {
  if (Array.isArray(v)) return v;
  if (typeof v !== 'string') return [];
  try {
    const parsed = JSON.parse(v);
    const poly =
      Array.isArray(parsed) && parsed.length === 1 && Array.isArray(parsed[0])
        ? parsed[0]
        : parsed;
    return Array.isArray(poly) ? poly : [];
  } catch {
    return [];
  }
}

/**
 * scenario 多边形字段归一：顶层 border、assets[].assetsCoordinates、
 * zones[].zonesCoordinates（三层 JSON 字符串 → 两层数组；显式 null → []
 * ——parsePolygonCoords(null) 天然返 []；类型契约保持两层，
 * 消费组件 HudSeaMap 零改动）。
 */
function normalizeScenarioPolygons(
  data: InsightApi.C2Scenario,
): InsightApi.C2Scenario {
  if (Array.isArray(data.border)) return data;
  const border = data.border as unknown;
  if (border === null || typeof border === 'string') {
    data.border = parsePolygonCoords(border);
  }
  for (const asset of data.assets ?? []) {
    const coords = asset?.assetsCoordinates as unknown;
    if (coords === null || typeof coords === 'string') {
      asset.assetsCoordinates = parsePolygonCoords(coords);
    }
  }
  for (const zone of data.zones ?? []) {
    const coords = zone?.zonesCoordinates as unknown;
    if (coords === null || typeof coords === 'string') {
      zone.zonesCoordinates = parsePolygonCoords(coords);
    }
  }
  return data;
}

/**
 * 拉取海防想定（免鉴权分发端点，响应经信封拦截器解包——data 直达业务体，
 * 无 version 双层嵌套（3.4.6）。想定为静态数据——启动期一次拉取，
 * 失败由调用方降级（海图不画海域照常渲染）。多边形字段就地归一为
 * 两层数组（见 normalizeScenarioPolygons）。
 */
export async function fetchC2Scenario(signal?: AbortSignal) {
  const data = await requestClient.get<InsightApi.C2Scenario>(
    '/v1/c2/scenario',
    { signal },
  );
  return normalizeScenarioPolygons(data);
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

  /** 跨链路 span 检索行（GET /spans/search：interface+ts 直查 DB，不受
   *  /traces 列表窗口限制——W2/W3 历史条目定位专用；backend 已按目标
   *  命中优先 + |Δts| 升序排序，首条即最优） */
  export interface SpanSearchItem {
    duration_ms?: null | number;
    id: number;
    interface?: string;
    name?: null | string;
    ok?: boolean;
    target_id?: null | string;
    trace_id?: null | string;
    ts?: null | string;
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

/**
 * L1 跨链路 span 检索（W2/W3 历史条目「查看」定位）：目标研判轮 trace
 * 可能已被 consult/coa 轮挤出 traces 列表窗口（前端启发式全落空），按
 * interface+ts 直查 backend DB 命中 span 所在链路；检索失败由调用方降级
 * 走列表内启发式。
 */
export async function fetchSpanSearch(
  params: { interfaces: string[]; targetId?: string; ts?: string },
  signal?: AbortSignal,
) {
  return requestClient.get<{ items: InsightApi.SpanSearchItem[] }>(
    '/v1/agent/insight/spans/search',
    {
      params: {
        interfaces: params.interfaces.join(','),
        target_id: params.targetId,
        ts: params.ts,
      },
      signal,
    },
  );
}
