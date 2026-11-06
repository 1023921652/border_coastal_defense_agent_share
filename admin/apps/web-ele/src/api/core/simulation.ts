import { requestClient } from '#/api/request';

/**
 * 指控平台仿真 API（backend app/simulation，HTTP 轮询替代原 WS 交互）。
 *
 * 路径相对 requestClient 的 baseURL（/api），最终 URL 为 /api/v1/c2/*（指控
 * 平台）或 /api/v1/agent/*（智能体平台），统一信封由 request.ts 拦截器解包，
 * 命中 vite proxy '^/api/v1'（不重写直连 backend :8000）；鉴权由拦截器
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
    /** AI 研判文案（海防智能体四段结构：【研判】恒出，【变化】【前兆】【稳定】轮间事实驱动，
     * 段间 \n 分隔前端 pre-line 分行渲染；null=本轮智能体降级，不打 AI 标签） */
    ai_assess?: null | string;
    alerts?: string[];
    asset_threats?: Record<string, number>;
    global_level_label?: string;
    global_threat_level?: 'high' | 'low' | 'moderate' | 'severe';
    main_attack_bearing?: number;
    main_attack_text?: string;
    priority_order?: string[];
    text?: string;
    [key: string]: any;
  }

  /** 态势卡片（subscriber 归一化前的原始卡，无 type 字段；reason 字段已永久删除） */
  export interface SituationCard {
    degraded_targets?: string[];
    generated_at: string;
    headline: string;
    priority: 'P0' | 'P1' | 'P2';
    situation_id: string;
    synthesis?: SituationSynthesis;
    targets: CardTarget[];
    [key: string]: any;
  }

  /** 方案帧（coa_result：structured 成功 / error 降级；card 为关联态势摘要） */
  export interface CoaResult {
    card?: SituationCard;
    error?: string;
    /** 方案智能体结构化输出（targets-only 下发载荷；error 帧恒缺） */
    structured?: CoaStructuredPlan;
    /** 指挥员修改后指令（NULL=未修改） */
    override?: CoaStructuredPlan;
    /** 帧来源："generate" 新生成（自动弹框）| "override" PUT 回写刷新（不重弹） */
    source?: string;
    situation_id: string;
    type: 'coa_result';
  }

  /** 任务简报帧（report_result：md 成功 / error 降级；card 为关联态势摘要） */
  export interface ReportResult {
    card?: SituationCard;
    error?: string;
    md?: string;
    /** 帧来源：当前恒 "generate"（新生成自动弹简报模态框） */
    source?: string;
    situation_id: string;
    type: 'report_result';
  }

  /** 单目标评审：合理性判定 + 不合理时的结构化调整意见（extra=forbid 严格契约） */
  export interface TargetReviewItem {
    /** 装备执行建议（≤500 字） */
    equipment_note?: string;
    /** 建议改用战术 id（≤3，须在战术库 T01~T12） */
    tactic_suggestion_ids?: string[];
    /** 战术调整说明（≤500 字） */
    tactic_note?: string;
    /** 目标编号（须在实际下发方案 targets 中） */
    tid: string;
    /** 合理性判定 */
    verdict: 'reasonable' | 'unreasonable';
  }

  /** 专家评审提交体（POST /v1/agent/situation/report-review；整包落 expert_review 列） */
  export interface ReportReviewParams {
    /** 总评（≤1000 字） */
    comment: string;
    /** 处置方案合理性总分 1~5 */
    score: number;
    /** 逐目标评审（全量提交，reasonable 判定也落库） */
    target_reviews: TargetReviewItem[];
  }

  /** 方案与评审回读（GET /v1/agent/situation/{sid}/coa；评审弹窗刷新/回看数据源） */
  export interface CoaReviewContext {
    /** 已提交的专家评审（null=未评审） */
    expert_review: null | ReportReviewRecord;
    /** 指挥员修改版（null=未修改；展示取 override ?? structured） */
    override: null | CoaStructuredPlan;
    situation_id: string;
    /** 智能体生成版（null=无方案） */
    structured: null | CoaStructuredPlan;
  }

  /** 已落库的专家评审记录（审计字段随行） */
  export interface ReportReviewRecord {
    comment?: string;
    reviewer_tenant_id?: null | number;
    reviewer_user_id?: null | number;
    score: number;
    situation_id?: string;
    target_reviews?: TargetReviewItem[];
  }

  // ============ 方案结构化数据（targets-only 下发载荷：InterceptionItem 同构，quantity 已废除） ============

  /** 软杀伤/警告查证条目（operator InterceptionItem 同构；layer 恒 0 软杀伤先导） */
  export interface SoftKillAllocation {
    capability: string;
    distance_km?: number;
    feasible?: boolean;
    intercept_t_s?: number;
    launch_t_s?: number;
    pk_effective?: number;
    reason?: string;
    unit_name: string;
    unit_uid?: string;
    [key: string]: any;
  }

  /** 硬拦截梯次行（layer 0~3 整数：0 软杀伤先导/1 远程/2 中程/3 末端；layer_name 中文层名） */
  export interface InterceptLayerItem {
    capability: string;
    distance_km?: number;
    feasible?: boolean;
    intercept_t_s?: number;
    layer?: number;
    layer_name?: string;
    launch_t_s?: number;
    pk_effective?: number;
    reason?: string;
    unit_name: string;
    unit_uid?: string;
    [key: string]: any;
  }

  /** 单目标行动指令 */
  export interface SingleTargetAction {
    action_id: string;
    actor: string;
    instruction: string;
    time_offset: number;
  }

  /** 逐目标处置指令（targets-only 契约；研判上下文字段不进指令——卡片已有） */
  export interface TargetPlanItem {
    actions: SingleTargetAction[];
    intercept_layers: InterceptLayerItem[];
    monitor_only?: boolean;
    name?: string;
    policy_note?: string;
    skip_reason?: null | string;
    soft_kills?: SoftKillAllocation[];
    /** 关联战术库 id（T01~T12；每目标 ≥1，编辑器行内校验） */
    tactic_ids?: string[];
    /** 战术标题展示串（多条用「+」连接；后端按 id 回填，编辑器提交时同步） */
    tactics?: string;
    tid: string;
    [key: string]: any;
  }

  /** 方案结构化整体（targets-only 下发载荷：仅 situation_id + targets；override 同构） */
  export interface CoaStructuredPlan {
    situation_id?: string;
    targets: TargetPlanItem[];
    [key: string]: any;
  }

  /** 战术库条目（GET /v1/c2/tactics 独立分发：不并入 knowledge——知识库字典
   * 直传 operator（extra=forbid），混入会被算子 422 拒绝） */
  export interface Tactic {
    detail: string;
    tactic_id: string;
    title: string;
  }

  /** 知识库（GET /v3/simulation/knowledge 下拉选项来源；2026-11 规范 v2 字典结构） */
  export interface DefenseKnowledge {
    /** 能力名 → 规格（units[].capabilities 按名引用此键） */
    capabilities: Record<
      string,
      {
        engages?: string[];
        label?: string;
        layer?: number;
        pk?: number;
        soft?: boolean;
      }
    >;
    units: Array<{
      asset?: string;
      capabilities?: string[];
      domain?: string;
      kind?: string;
      magazine?: number;
      name: string;
      range_km?: number;
      reaction_s?: number;
      simultaneous?: number;
      uid: string;
    }>;
    [key: string]: any;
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
    /** situation_id → 最新任务简报帧（任务终结闭环） */
    report_by_sid: Record<string, ReportResult>;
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
    '/v1/c2/state',
    { params: { limit, since }, signal },
  );
}

/** 启动/重启剧本（幂等） */
export async function startScriptApi() {
  return requestClient.post<SimulationApi.ScriptStatus>(
    '/v1/c2/script/start',
  );
}

/** 置停剧本 */
export async function stopScriptApi() {
  return requestClient.post<SimulationApi.ScriptStatus>(
    '/v1/c2/script/stop',
  );
}

/** 处置方案生成请求（结果经轮询 events 的 coa_result 帧回流） */
export async function requestCoaApi(params: SimulationApi.CoaRequestParams) {
  return requestClient.post<{ dispatched: boolean; situation_id: string }>(
    '/v1/agent/situation/coa-request',
    params,
  );
}

/** 指挥员修改后指令回写（targets-only 整包覆盖 coa_override_json + 推帧刷新大屏） */
export async function updateCoaApi(
  sid: string,
  override: SimulationApi.CoaStructuredPlan,
) {
  return requestClient.put<{ dispatched: boolean; situation_id: string }>(
    `/v1/agent/situation/${sid}/coa`,
    { situation_id: sid, targets: override.targets ?? [] },
  );
}

/** 拉取防御知识库（装备/能力清单，方案编辑下拉选项来源） */
export async function fetchKnowledgeApi() {
  return requestClient.get<{
    data: SimulationApi.DefenseKnowledge;
    version: string;
  }>('/v1/c2/knowledge');
}

/** 拉取战术库（方案编辑战术多选下拉选项来源；独立分发端点） */
export async function fetchTacticsApi() {
  return requestClient.get<{
    data: SimulationApi.Tactic[];
    version: string;
  }>('/v1/c2/tactics');
}

/** 任务终结通知（指控语义：GET 传送态势 id 通知任务执行完成；简报经轮询 events
 *  的 report_result 帧回流自动弹模态框） */
export async function completeTaskApi(situationId: string) {
  return requestClient.get<{ dispatched: boolean; situation_id: string }>(
    '/v1/agent/situation/task-complete',
    { params: { situation_id: situationId } },
  );
}

/** 专家处置方案合理性评审回传（逐目标 verdict + 调整意见；同行覆盖 expert_review 列） */
export async function submitReportReviewApi(
  situationId: string,
  params: SimulationApi.ReportReviewParams,
) {
  return requestClient.post<{ saved: boolean; situation_id: string }>(
    '/v1/agent/situation/report-review',
    { situation_id: situationId, ...params },
  );
}

/** 处置方案与评审回读（MySQL 真相源；评审弹窗内存 miss 时兜底，展示取 override ?? structured） */
export async function getSituationCoaApi(situationId: string) {
  return requestClient.get<SimulationApi.CoaReviewContext>(
    `/v1/agent/situation/${situationId}/coa`,
  );
}
