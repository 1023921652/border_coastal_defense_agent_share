import { requestClient } from '#/api/request';

/**
 * 指控平台仿真 API（backend app/simulation，HTTP 轮询替代原 WS 交互）。
 *
 * 契约对齐接口文档 V1.0（camelCase；坐标系经纬度度 + 米 + m/s；createTime
 * 统一 `YYYY-MM-DD HH:MM:SS` 北京时间）。路径相对 requestClient 的 baseURL
 * （/api），最终 URL 为 /api/v1/c2/*（指控平台）或 /api/v1/agent/*（智能体
 * 平台），统一信封由 request.ts 拦截器解包，命中 vite proxy '^/api/v1'
 * （不重写直连 backend :8000）；鉴权由拦截器注入 access token（401 自动
 * 走刷新链）。
 */
export namespace SimulationApi {
  /** 目标位置明细（经纬度度；speed m/s；rcs；可为 null） */
  export interface TargetPosition {
    latitude?: null | number;
    longitude?: null | number;
    rcs?: number;
    speed?: null | number;
  }

  /** 态势卡片目标项（契约对齐 backend assembly.build_card_targets：主键 uuid） */
  export interface CardTarget {
    alerts?: string[];
    domain?: string;
    iff?: string;
    intentConfidence?: number;
    intentLabel?: string;
    position?: TargetPosition;
    status?: 'failed' | 'ok';
    threatIndex?: number;
    threatLevel?: string;
    threatLevelLabel?: string;
    type?: string;
    typeLabel?: string;
    uuid: string;
    [key: string]: any;
  }

  /** 综合态势（operator assess_situation 输出 camel 透传） */
  export interface SituationSynthesis {
    /** AI 研判文案（海防智能体四段结构：【全局态势】恒出，【轮间变化】【前兆预警】
     * 【预警抖动】记忆驱动，段间 \n 分隔前端 pre-Line 分行渲染；null=本轮
     * 智能体降级，不打 AI 标签） */
    aiAssess?: null | string;
    alerts?: string[];
    assetThreats?: Record<string, number>;
    globalLevelLabel?: string;
    globalThreatLevel?: 'high' | 'low' | 'moderate' | 'severe';
    mainAttackBearing?: null | number;
    mainAttackText?: string;
    priorityOrder?: string[];
    targetSummaries?: Record<string, any>[];
    [key: string]: any;
  }

  /** 态势卡片（POST /api/v1/c2/situation 归一化帧 data；priority 已随 V1.0 契约删除） */
  export interface SituationCard {
    createTime: string;
    /** 研判降级目标 uuid 列表（算子失败目标；可能空） */
    degradedTargets?: string[];
    headline: string;
    situationId: string;
    synthesis?: SituationSynthesis;
    targets: CardTarget[];
    [key: string]: any;
  }

  // ============ 处置方案结构化数据（operator generate_defense_plan 六键；单位 m / s / m/s） ============

  /** 拦截条目（operator InterceptionItem 同构；layer 0~3：0 软杀伤先导/1 远程/2 中程/3 末端） */
  export interface InterceptionItem {
    /** 拦截能力名（知识库 capabilities 键） */
    capability?: string;
    /** 距离 m */
    distance?: number;
    /** 可行性（false 时 reason 给原因） */
    feasible?: boolean;
    /** 拦截时刻（任务开始后偏移 s） */
    intercept?: number;
    /** 梯次层号 0~3 */
    layer?: number;
    /** 中文层名 */
    layerName?: string;
    /** 修正后拦截概率 */
    pkEffective?: number;
    reason?: string;
    unitAsset?: string;
    unitKind?: string;
    unitName?: string;
    unitUid?: string;
    [key: string]: any;
  }

  /** 方案全局概览（operator summary 键） */
  export interface PlanSummary {
    globalLevelLabel?: string;
    globalThreatLevel?: string;
    graphEdges?: number;
    graphNodes?: number;
    nConstrained?: number;
    nIntercepted?: number;
    nMonitored?: number;
    nSkipped?: number;
    nTargets?: number;
    [key: string]: any;
  }

  /** 逐目标行动指令（时序行动行） */
  export interface TargetPlanAction {
    action?: string;
    actor?: string;
    actorUid?: string;
    tOffsetS?: number;
    uuid?: string;
  }

  /** 逐目标处置安排（方案核心数据行） */
  export interface TargetPlanItem {
    actions?: TargetPlanAction[];
    assigned?: boolean;
    /** 累计拦截概率 */
    cumulativePk?: number;
    intentLabel?: string;
    interceptLayers?: InterceptionItem[];
    monitorOnly?: boolean;
    policyNote?: string;
    skipReason?: null | string;
    /** 软杀伤/警告查证（单条；null=无） */
    softKill?: InterceptionItem | null;
    /** TCPA s（≤0 表示远离） */
    tcpa?: number;
    threatIndex?: number;
    threatLevelLabel?: string;
    uuid: string;
    [key: string]: any;
  }

  /** 时间线行 */
  export interface PlanTimelineItem {
    action?: string;
    actor?: string;
    tOffsetS?: number;
    uuid?: string;
  }

  /** 资源消耗行（magazine -1=不限） */
  export interface ResourceUsageItem {
    asset?: string;
    kind?: string;
    magazine?: number;
    name?: string;
    uid?: string;
    used?: number;
  }

  /** 算子方案六键载荷（coa_result 帧 / agent_tasks.plan_json / PUT override 同构） */
  export interface CoaPlanPayload {
    planText?: string;
    resourceUsage?: ResourceUsageItem[];
    summary?: PlanSummary;
    targetPlans?: TargetPlanItem[];
    timeline?: PlanTimelineItem[];
    [key: string]: any;
  }

  /** 方案帧（coa_result：方案五键成功 / error 降级；帧 type 由端点注入） */
  export interface CoaResult {
    /** 方案时间：服务端收帧时刻（北京时间 YYYY-MM-DD HH:MM:SS）；调用方自带时以其为准 */
    createTime?: string;
    error?: string;
    headline?: string;
    planText?: string;
    resourceUsage?: ResourceUsageItem[];
    situationId: string;
    /** 帧来源："generate" 新生成（自动弹框）| "override" PUT 回写刷新（不重弹） */
    source?: string;
    summary?: PlanSummary;
    targetPlans?: TargetPlanItem[];
    timeline?: PlanTimelineItem[];
    type: 'coa_result';
  }

  /** 任务简报帧（report_result：md 成功 / error 降级；按 taskId 索引） */
  export interface ReportResult {
    error?: string;
    md?: string;
    /** 帧来源：当前恒 "generate"（新生成自动弹简报模态框） */
    source?: string;
    taskId: string;
    type: 'report_result';
  }

  /** 单目标评审：合理性判定 + 不合理时的结构化调整意见（extra=forbid 严格契约） */
  export interface TargetReviewItem {
    /** 装备调整说明（≤500 字；verdict=unreasonable 时须至少一条意见） */
    equipment_note?: string;
    /** 战术调整说明（≤500 字） */
    tactic_note?: string;
    /** 合理性判定 */
    verdict: 'reasonable' | 'unreasonable';
    /** 目标 uuid（须在实际下发方案 targetPlans 中） */
    uuid: string;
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
    override: null | CoaPlanPayload;
    situationId: string;
    /** 算子生成版（null=无方案） */
    structured: null | CoaPlanPayload;
  }

  /** 已落库的专家评审记录（审计字段随行） */
  export interface ReportReviewRecord {
    comment?: string;
    reviewer_tenant_id?: null | number;
    reviewer_user_id?: null | number;
    score: number;
    situationId?: string;
    target_reviews?: TargetReviewItem[];
  }

  /** 知识库（GET /v1/c2/knowledge；V1.0 camel 结构，range/reaction/interceptSpeed 单位 m / s / m/s） */
  export interface DefenseKnowledge {
    /** 能力名 → 规格（units[].capabilities 按名引用此键） */
    capabilities: Record<
      string,
      {
        /** 可交战目标类型（uav|boat） */
        engages?: string[];
        label?: string;
        layer?: number;
        pk?: number;
        soft?: boolean;
      }
    >;
    featureRules?: Record<string, any>;
    intentPolicies?: Record<string, any>;
    units: Array<{
      asset?: string;
      capabilities?: string[];
      domain?: string;
      /** m/s */
      interceptSpeed?: number;
      kind?: string;
      /** -1=不限 */
      magazine?: number;
      name?: string;
      /** m */
      range?: number;
      /** s */
      reaction?: number;
      simultaneous?: number;
      uid: string;
    }>;
    [key: string]: any;
  }

  /** 归一化帧：card 包装帧 | 方案帧 | 其他（向前兼容） */
  export type SimFrame =
    | { data: SituationCard; type: 'card' }
    | CoaResult
    | ReportResult
    | Record<string, any>;

  /** 事件缓冲项（seq 单调，客户端按序回放） */
  export interface SimEvent {
    frame: SimFrame;
    seq: number;
  }

  /** 仿真航迹快照（backend 扁平化：经纬度度 / altitude m / speed m/s） */
  export interface TrackPoint {
    altitude: number;
    domain: string;
    iff: 'friendly' | 'hostile' | 'unknown';
    latitude: number;
    longitude: number;
    rcs: number;
    speed: number;
    t: number;
    type: string;
    uuid: string;
  }

  /** GET /state 单响应合并体 */
  export interface SimulationStateResp {
    /** situationId → 最新方案帧（保 50） */
    coa_by_sid: Record<string, CoaResult>;
    events: SimEvent[];
    latest_card: null | SituationCard;
    next_cursor: number;
    /** taskId → 最新任务简报帧（任务终结闭环；保 50） */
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

  /** 处置方案生成请求（POST /v1/agent/coa-request；目标 uuid 列表） */
  export interface CoaRequestParams {
    constraints?: string;
    suggestions?: string;
    targets: string[];
  }

  /** 任务推送体（POST /v1/agent/task；taskId 指控侧生成，本端 localStorage 取号） */
  export interface TaskPushParams {
    /** `YYYY-MM-DD HH:MM:SS` 北京时间 */
    createTime: string;
    /** 指控侧生成的任务号（1~64 字符） */
    taskId: string;
    /** 定稿方案（override 优先） */
    plan: CoaPlanPayload;
    situationId: string;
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
  return requestClient.post<{ dispatched: boolean }>(
    '/v1/agent/coa-request',
    params,
  );
}

/** 指挥员修改后方案回写（五键整包覆盖 coa_override_json + 推帧刷新大屏） */
export async function updateCoaApi(
  sid: string,
  override: SimulationApi.CoaPlanPayload,
) {
  return requestClient.put<{ dispatched: boolean; situationId: string }>(
    `/v1/agent/situation/${sid}/coa`,
    { situationId: sid, ...override },
  );
}

/** 拉取防御知识库（装备/能力清单，方案展示单位换算来源；
 *  data 直达业务体，无 version 双层嵌套（3.5.6）） */
export async function fetchKnowledgeApi() {
  return requestClient.get<SimulationApi.DefenseKnowledge>(
    '/v1/c2/knowledge',
  );
}

/** 任务推送（指控下发任务：按 taskId upsert 落库 + 回显） */
export async function pushTaskApi(params: SimulationApi.TaskPushParams) {
  return requestClient.post<{ ok: boolean; taskId: string }>(
    '/v1/agent/task',
    params,
  );
}

/** 任务终结通知（指控语义：GET 传送 taskId 通知任务执行完成；简报经轮询
 * events 的 report_result 帧回流自动弹模态框） */
export async function completeTaskApi(taskId: string) {
  return requestClient.get<{ ok: boolean }>(
    '/v1/agent/task-complete',
    { params: { taskId } },
  );
}

/** 专家处置方案合理性评审回传（逐目标 verdict + 调整意见；同行覆盖 expert_review 列） */
export async function submitReportReviewApi(
  situationId: string,
  params: SimulationApi.ReportReviewParams,
) {
  return requestClient.post<{ saved: boolean; situationId: string }>(
    '/v1/agent/situation/report-review',
    { situationId, ...params },
  );
}

/** 处置方案与评审回读（MySQL 真相源；评审弹窗内存 miss 时兜底，展示取 override ?? structured） */
export async function getSituationCoaApi(situationId: string) {
  return requestClient.get<SimulationApi.CoaReviewContext>(
    `/v1/agent/situation/${situationId}/coa`,
  );
}
