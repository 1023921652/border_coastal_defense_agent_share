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
    /** 意图 BetP 分布（backend 降序+中文 label；旧卡/降级目标无键） */
    intentBetp?: null | Array<{ intent: string; label: string; p: number }>;
    position?: TargetPosition;
    status?: 'failed' | 'ok';
    threatIndex?: number;
    threatLevel?: string;
    threatLevelLabel?: string;
    /** AHP 威胁四准则得分（中文键 0-1；旧卡/降级目标无键） */
    threatCriteria?: null | Record<string, number>;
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

  // ============ 处置方案结构化数据（tasks 新契约：算子输出 / coa-result 帧 / coa-post body / override 落库四处同构） ============

  /** taskType → 确定性中文标签（backend TASK_TYPE_LABELS 镜像，非 LLM 自由发挥） */
  export const TASK_TYPE_LABELS: Record<string, string> = {
    intercept: '拦截',
    monitor: '监视',
    'soft kill': '软杀伤',
    none: '无',
  };

  /** 任务项装备条目（equipmentType=units[].name；equipmentTypeCode=uid 类编码原样透传；domain：air 空中 / surface 水面） */
  export interface EquipmentItem {
    domain?: 'air' | 'surface';
    /** 装备类型编码（知识库 units[].uid 类编码，如 UNIT-UAV） */
    equipmentTypeCode?: string;
    /** 装备类型名（知识库 units[].name） */
    equipmentType?: string;
    /** 数量 */
    quantity?: number;
    [key: string]: any;
  }

  /** 任务项（四方同构核心行；组任务 targetUuids 多项共享弹药额度） */
  export interface PlanTask {
    /** 装备清单（空数组=纯监视/无装备任务） */
    equipments?: EquipmentItem[];
    /** 任务级处置文本（必填） */
    planText?: string;
    /** monitor 监视 | soft kill 软杀伤 | intercept 拦截 | none 无 */
    taskType?: 'intercept' | 'monitor' | 'none' | 'soft kill';
    /** taskType 确定性映射标签 */
    taskTypeLabel?: string;
    /** 处置目标 uuid（非空；组任务如 ['T01','T02']） */
    targetUuids?: string[];
    [key: string]: any;
  }

  /** 三键方案载荷 {situationId, headline, targetPlans}（override 落库多一 taskId 审计键） */
  export interface CoaPlanPayload {
    headline?: string;
    situationId?: string;
    targetPlans?: PlanTask[];
    /** override 落库审计键（coa-post 写入；structured 版无） */
    taskId?: string;
    [key: string]: any;
  }

  /** 方案帧（coa_result 三键 / error 降级恰一；帧 type 由端点注入） */
  export interface CoaResult {
    /** 方案时间：服务端收帧时刻（北京时间 YYYY-MM-DD HH:MM:SS）；调用方自带时以其为准 */
    createTime?: string;
    error?: string;
    headline?: string;
    situationId: string;
    targetPlans?: PlanTask[];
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

  /** 处置方案生成请求（POST /v1/agent/coa-request；6.2 异构目标列表） */
  export interface CoaRequestParams {
    suggestions?: string;
    /** 异构目标列表：str=单目标各成一组 / string[]=目标组（组内共享弹药额度） */
    targets: Array<string | string[]>;
  }

  /** 方案任务下发体（POST /v1/agent/coa-post；无论是否调整过 3.3 推送的方案，下发任务时都调本端点） */
  export interface CoaPostParams {
    headline: string;
    situationId: string;
    targetPlans: PlanTask[];
    /** 指控侧生成的任务号（本端 localStorage 1~9999 循环取号；同 taskId 重推幂等覆盖） */
    taskId: string;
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

/** 拉取防御知识库（装备/能力清单，方案展示单位换算来源；
 *  data 直达业务体，无 version 双层嵌套（3.5.6）） */
export async function fetchKnowledgeApi() {
  return requestClient.get<SimulationApi.DefenseKnowledge>(
    '/v1/c2/knowledge',
  );
}

/** 方案任务下发（6.4 修订 coa-post：backend 落卡行 task_id +
 *  coa_override_json，不回环推帧——大屏由前端提交成功后本地写帧刷新；
 *  同 taskId 重推幂等覆盖，换 taskId 重推清旧简报） */
export async function postCoaTaskApi(params: SimulationApi.CoaPostParams) {
  return requestClient.post<{ ok: boolean }>(
    '/v1/agent/coa-post',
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
