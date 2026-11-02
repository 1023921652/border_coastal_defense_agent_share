import { requestClient } from '#/api/request';

/**
 * 指控平台仿真 API（backend app/simulation，HTTP 轮询替代原 WS 交互）。
 *
 * 路径相对 requestClient 的 baseURL（/api），最终 URL 为 /api/v3/*，
 * 命中 vite proxy '^/api/v3'（不重写直连 backend :8000）；鉴权由拦截器
 * 注入 access token（401 自动走刷新链）。
 */
export namespace SimulationApi {
  /** 目标位置明细（x/y km 原点指挥所；speed m/s、heading 0-360°，可为 null） */
  export interface TargetPosition {
    heading?: null | number;
    lat?: null | number;
    lon?: null | number;
    speed?: null | number;
    x?: null | number;
    y?: null | number;
  }

  /** 态势卡片目标项（契约对齐 backend assembly.build_card_targets：主键 tid） */
  export interface CardTarget {
    alerts?: string[];
    domain?: string;
    iff?: string;
    intent_confidence?: number;
    intent_label?: string;
    name?: string;
    position?: TargetPosition;
    status?: string;
    threat_index?: number;
    threat_level?: string;
    threat_level_label?: string;
    tid: string;
    type?: string;
    type_label?: string;
    [key: string]: any;
  }

  /** 综合态势（契约对齐 backend operator AssessSituationOutput 全字段透传） */
  export interface SituationSynthesis {
    alerts?: string[];
    asset_threats?: Record<string, number>;
    global_level_label?: string;
    global_threat_level?: 'low' | 'normal' | 'important' | 'severe';
    main_attack_bearing?: number;
    main_attack_text?: string;
    priority_order?: string[];
    text?: string;
    [key: string]: any;
  }

  /** 态势卡片（subscriber 归一化前的原始卡，无 type 字段） */
  export interface SituationCard {
    degraded_targets?: string[];
    generated_at: string;
    headline: string;
    priority: 'P0' | 'P1' | 'P2';
    reason: string;
    situation_id: string;
    synthesis?: SituationSynthesis;
    targets: CardTarget[];
    [key: string]: any;
  }

  /** 方案帧（coa_result：md 成功 / error 降级；card 为关联态势摘要） */
  export interface CoaResult {
    card?: SituationCard;
    error?: string;
    md?: string;
    situation_id: string;
    type: 'coa_result';
  }

  /** 归一化帧：card 包装帧 | 方案帧 | 其他（向前兼容） */
  export type SimFrame =
    | { data: SituationCard; type: 'card' }
    | CoaResult
    | Record<string, any>;

  /** 事件缓冲项（seq 单调，客户端按序回放） */
  export interface SimEvent {
    frame: SimFrame;
    seq: number;
  }

  /** 仿真航迹快照（backend 扁平化，speed 单位 m/s） */
  export interface TrackPoint {
    heading: number;
    iff: 'friendly' | 'hostile' | 'unknown';
    lat: number;
    lon: number;
    name: string;
    rcs: number;
    speed: number;
    target_id: string;
    timestamp: number;
    type: string;
    x: number;
    y: number;
  }

  /** GET /state 单响应合并体 */
  export interface SimulationStateResp {
    coa_by_sid: Record<string, CoaResult>;
    events: SimEvent[];
    latest_card: null | SituationCard;
    next_cursor: number;
    running: boolean;
    started_at: null | number;
    tick: number;
    tracks: TrackPoint[];
    truncated: boolean;
  }

  /** POST /script/start|stop 返回体 */
  export interface ScriptStatus {
    already_running?: boolean;
    running: boolean;
    started_at: null | number;
    tick: number;
  }

  export interface CoaRequestParams {
    constraints?: string;
    situation_id: string;
    suggestion?: string;
  }
}

/** 轮询仿真状态（since=-1 首次全量；signal 供组件卸载中断） */
export async function fetchSimulationState(
  since: number,
  limit = 100,
  signal?: AbortSignal,
) {
  return requestClient.get<SimulationApi.SimulationStateResp>(
    '/v3/simulation/state',
    { params: { limit, since }, signal },
  );
}

/** 启动/重启剧本（幂等） */
export async function startScriptApi() {
  return requestClient.post<SimulationApi.ScriptStatus>(
    '/v3/simulation/script/start',
  );
}

/** 置停剧本 */
export async function stopScriptApi() {
  return requestClient.post<SimulationApi.ScriptStatus>(
    '/v3/simulation/script/stop',
  );
}

/** 处置方案生成请求（结果经轮询 events 的 coa_result 帧回流） */
export async function requestCoaApi(params: SimulationApi.CoaRequestParams) {
  return requestClient.post<{ dispatched: boolean; situation_id: string }>(
    '/v3/situation/coa-request',
    params,
  );
}
