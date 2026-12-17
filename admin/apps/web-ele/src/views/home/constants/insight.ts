/**
 * 智能体分析透视大屏渲染常量：意图/威胁/敌我 label 映射与 HUD 色板。
 *
 * 意图 8 类与威胁四级阈值/label 镜像自 operator 契约（operator/app/schemas.py
 * INTENT_LABELS / THREAT_LEVEL_LABELS）——backend 不分发枚举字典，前端渲染
 * 层自持映射；operator 枚举演进时同步改这里。
 */

/** 意图 8 类枚举 → 中文 label（betp 键渲染） */
export const INTENT_LABELS: Record<string, string> = {
  normal_transit: '正常通行',
  patrol: '巡察巡逻',
  recon: '观察侦察',
  approach: '接近进入',
  shadowing: '跟踪监视',
  evading: '规避逃逸',
  suspicious: '可疑活动',
  confrontation: '对抗活动',
};

/** 目标类型两值枚举 → 中文（V1.0 契约 uav/boat；typeLabel 缺席时兜底） */
export const TYPE_LABELS: Record<string, string> = {
  boat: '船',
  uav: '无人机',
};

/** typeLabel 兜底：卡/摘要自带 typeLabel 用原值，缺席按 type 两值映射，均无 '--' */
export function typeLabelOf(t?: {
  type?: string;
  typeLabel?: string;
}): string {
  if (t?.typeLabel) return t.typeLabel;
  return TYPE_LABELS[t?.type ?? ''] ?? '--';
}

/** 威胁四级 → { label, color }（等级由后端给出，阈值仅注释参考：0.32/0.55/0.75） */
export const THREAT_LEVELS: Record<
  string,
  { color: string; label: string }
> = {
  low: { label: '低', color: '#2ECC71' },
  moderate: { label: '一般', color: '#FF9F43' },
  high: { label: '重要', color: '#FF6B6B' },
  severe: { label: '严重', color: '#FF4757' },
};

/** 敌我识别 → 标记色（海图/队列色点） */
export const IFF_COLORS: Record<string, string> = {
  friendly: '#2ECC71',
  hostile: '#FF4757',
  unknown: '#FF9F43',
};

/** 敌我识别 → 中文（W2 身份行等文案） */
export const IFF_LABELS: Record<string, string> = {
  friendly: '友方',
  hostile: '敌方',
  unknown: '未知',
};

/** 算子/c2 接口短名 → 中文（W7 流水 + L1 叶行名优先源 + W1 任务树子任务名
 *  ——tracks_window/assess_intent/evaluate_threat/assess_situation/
 *  c2_push_situation 五键与 W1 任务树/用户层级措辞对应（意图/威胁逐目标行
 *  显示「{tid}意图研判」格式），改名须两侧同步） */
export const OPERATOR_LABELS: Record<string, string> = {
  supervisor_activation: '周期性激活主控调度智能体',
  supervisor_activation_start: '激活主控调度智能体',
  supervisor_dispatch: '调度海防研判graph',
  // 主控咨询轮（backend ToolTraceMiddleware 埋点：interface=工具名 +
  // supervisor_consult 轮根，与 middleware/tool_trace.py 的 _TOOL_TITLES
  // 双端镜像，改名须两侧同步）
  supervisor_consult: '主控咨询轮次',
  route_to_maritime_consult: '海防咨询智能体',
  route_to_coa: '生成处置方案',
  route_to_rag_search: '检索知识库',
  route_to_weather: '查询气象',
  op_coa: '处置方案算子直调',
  get_current_time: '查询当前时间',
  ui_open_panel: '打开面板',
  ui_close_panel: '关闭面板',
  ui_toggle_maximize: '切换最大化',
  ui_minimize_panel: '最小化面板',
  ui_toggle_sidebar: '切换侧边栏',
  scenario_context: '想定上下文拉取',
  assess_intent: '意图研判',
  evaluate_threat: '威胁评估',
  activate_situation_agent: '激活态势分析智能体',
  assess_situation: '多目标态势装配',
  c2_push_situation: '综合态势推送',
  generate_defense_plan: '方案生成',
  maritime_round: '研判轮次',
  tracks_window: '航迹窗口获取',
  maritime_analyze: '态势综合·研判收尾',
  situation_agent: '态势分析智能体',
  coa_round: '方案生成轮次',
  report_round: '任务简报生成',
  c2_push_coa: '方案结果推送',
  c2_push_report: '任务简报推送',
  c2_get_scenario: '想定拉取',
  c2_get_knowledge: '知识库拉取',
  c2_get_target_history: '目标航迹史拉取',
};

/** 六证据 BPA 键（operator EVIDENCE_KEYS，固定中文） */
export const EVIDENCE_KEYS = [
  'E1类型敌我',
  'E2逼近态势',
  'E3高度/海域剖面',
  'E4机动模式',
  'E5速度剖面',
  'E6边境平行',
] as const;

/** 目标身份色（V3 原型三色循环：队列边框/海图尾迹/W7 色点同源） */
export const TARGET_COLORS = ['#FF9F43', '#00E5FF', '#2ECC71'] as const;

/** 算子/c2 接口短名 → W7 徽章分类色（算子沿旧色 / c2 类紫） */
export const OPERATOR_BADGE_COLORS: Record<string, string> = {
  assess_intent: '#FF9F43',
  evaluate_threat: '#FF9F43',
  assess_situation: '#A55BEA',
  generate_defense_plan: '#2ECC71',
  c2_push_situation: '#A55BEA',
  c2_push_coa: '#A55BEA',
  c2_push_report: '#A55BEA',
  c2_get_scenario: '#8E7CC3',
  c2_get_knowledge: '#8E7CC3',
  c2_get_target_history: '#8E7CC3',
};

/** L1 Trace 业务阶段号 → 标签（backend trace_spans.stage_no 镜像；
 *  六阶段叙事口径与 W1 矩阵列/TraceOverlay 管线树一致——阶段名即
 *  该阶段叙事对应的智能体角色名） */
export const STAGE_LABELS: Record<number, string> = {
  1: 'Ⅰ 主控智能体',
  2: 'Ⅱ 海防研判graph',
  3: 'Ⅲ 态势分析智能体',
  4: 'Ⅳ 方案生成智能体',
  5: 'Ⅴ 任务监控智能体',
  6: 'Ⅵ 任务复盘智能体',
};

/** span agent → 色板（L1 徽章/时间轴色条；W7 c2 徽章同源；supervisor 金=主控叙事） */
export const TRACE_AGENT_COLORS: Record<string, string> = {
  supervisor: '#FFD166',
  research: '#00E5FF',
  operator: '#FF9F43',
  c2: '#A55BEA',
  plan: '#2ECC71',
  plan_agent: '#2ECC71',
  report: '#FF6B81',
};

/** 任务类型 taskType → { label, color }（W5 方案卡 tag 着色；tasks 新契约
 *  帧无 source，改按帧内主导任务类型着色——backend TASK_TYPE_LABELS 镜像） */
export const TASK_TYPE_STYLES: Record<
  string,
  { color: string; label: string }
> = {
  intercept: { label: '拦截', color: '#FF4757' },
  'soft kill': { label: '软杀伤', color: '#FF9F43' },
  monitor: { label: '监视', color: '#00E5FF' },
  none: { label: '无', color: '#7C93B0' },
};

/** 海防管控区域 kind → 中文标签（backend app/c2/knowledge.py _ZONE_KIND_INFO 镜像） */
export const ZONE_KIND_LABELS: Record<string, string> = {
  early_warning: '预警区',
  identification: '识别区',
  alert: '告警圈',
  territorial_sea: '领海',
  contiguous_zone: '毗连区',
  eez: '专属经济区',
};

/** 深空 HUD 色板 token（组件样式统一引用，避免散落硬编码） */
export const HUD = {
  bg0: '#070B14',
  bg1: '#0C1322',
  bg2: '#111A2E',
  cyan: '#00E5FF',
  green: '#2ECC71',
  line: 'rgba(0, 229, 255, 0.14)',
  orange: '#FF9F43',
  purple: '#A55BEA',
  red: '#FF4757',
  text: '#E6F0FF',
  textDim: 'rgba(230, 240, 255, 0.55)',
} as const;
