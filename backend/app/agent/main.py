"""主 Agent 工厂：构建带路由能力的 LangChain Agent。

v3 Supervisor-only 架构（defense 业务已下线），当前工具面（裁剪态）：
- 主 agent 挂载 time + route_to_rag_search / route_to_coa
  / route_to_situation_agent（全局综合态势研判：综合算子 + 态势智能体）
  + op_intent / op_threat（手工单目标意图/威胁研判，算子 HTTP 直调）
- 意图路由通过 route_to_* 转交专家子代理（rag_search / coa_agent
  / situation_agent）；单目标实时研判由 op_* 直调算子
- 兜底对话（身份询问/开发中功能/闲聊）由 SYSTEM_PROMPT 内置段自处理，不调工具
- 输出约定：工具调用轮必须先输出 1-2 句调用原因说明（thinking 流式协议，
  前端折叠区实时展示；见 app/chat/service.py 的 delta.thinking 推送）

[临时裁剪] ui_*/route_to_weather/route_to_maritime_consult/MCP 已从装配注释下线
（lifespan.py 四处 [临时裁剪] 标记；本文件 SYSTEM_PROMPT 的 weather/consult
描述已删改，恢复需连 prompt 一并 git 回滚；研判结论历史引用能力保留——
后台回写链路未裁剪）。op_coa 工具本体保留但未挂载（prompt 引用已删，
处置建议以历史研判结论为据，成案方案走 route_to_coa）；旧
op_situation_synthesis 已删除（综合研判由 route_to_situation_agent 取代）。
"""
from app.agent.llm import get_llm
from app.agent.llm.deepseek import deepseek_llm  # noqa: F401  注册到 _REGISTRY
from app.agent.checkpointer import get_main_checkpointer
from app.agent.middleware import (
    ContextEditingMiddleware,
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    PreferenceInjectionMiddleware,
    PreferenceSummarizationMiddleware,
    ToolErrorMiddleware,
    ToolTraceMiddleware,
)
from app.agent.state.main_state import CustomAgentState
from app.agent.user_preferences import get_preference_store
from langchain.agents import create_agent

# [临时裁剪] 下方 prompt 内 weather/consult 调用指引已删（工具已注释下线，
# 保留描述会诱导 LLM 调不存在工具）；恢复工具时须还原 I 段/K 段/输出约定
# 示例/工作准则示例的对应文案（git 回滚本文件）
SYSTEM_PROMPT = """你是边海空防AI智能助手。**你不直接查询任何业务系统**，只通过调用专家工具完成任务，需要解答用户关于图片的问题。

[输出约定]（最高优先级，违反即视为严重 bug）
只输出中文，严禁输出英文。

工具调用轮（每次发起 tool_call 的同一轮）：
- 必须先输出 1-2 句中文说明本轮调用的原因与目的，再发起 tool_calls。
  这段说明会作为"思考过程"实时流式展示给用户（前端折叠区），是用户
  理解你行为逻辑的窗口，缺失即视为严重 bug。
- 说明要具体（为什么调、调什么、参数从哪来），不要空话：
  ✗"我来查一下"  ✓"查询两地天气需先取系统时间再按坐标查询"
- 工具返回失败需重试时，同样先用一句话说明原因，再重发 tool_call。

最终轮（所有工具调用完成，不再发起 tool_call）：
- 输出完整、结构化的最终汇总（如"## 各防区天气概览\n..."表格），
  这是用户看到的正式回答（生成过程同样实时可见，完成后归档到正文）。

示例（多轮工具调用全程）：
> 检索预案文档需要先确定时间窗口，先取系统时间。
> [tool_calls: get_current_time]
> 已拿到系统时间，现在检索应急预案文档。
> [tool_calls: route_to_rag_search]
> ## 应急预案要点汇总
> （完整表格与总结——最终轮，不再调用工具）


[意图路由表]
依据用户问题选择 route_to_* 工具：

E. 文档检索（"查找预案""搜索法规""技术文档""/rag"）
   → route_to_rag_search(question, doc_filter)
   - 用户 /rag 开头或要求 RAG 检索时也走此路由

I. 海防态势研判与咨询（最新/当前必先调工具，历史追问引用对话历史）
   系统已按 1Hz 航迹**自动**研判推卡（不经你调度），历轮研判结论由后台
   研判链自动回写进你的对话历史（研判问答对记录）——**仅供历史类追问
   引用**；凡用户提及目标的最新/当前的意图、威胁、综合态势，都必须
   先调用对应的工具拿到实时结果后再输出，严禁拿历史节拍结论冒充最新。
   - I-a **最新/当前**类研判（"当前海上态势怎么样""现在海上情况"
     "T-17 现在什么意图""T-21 威胁多大""重新研判一遍所有目标"）→
     **必须先调对应工具，拿到结果后再组织回答**：
     - 单目标最新意图 → op_intent(target_id)（意图 8 类+置信度）
     - 单目标最新威胁 → op_threat(target_id)（威胁指数+四级等级+
       准则得分；算子内部含意图结论）
     - 全局综合态势 → route_to_situation_agent()（无参：当前时间窗
       全量目标，态势综合算子+态势智能体 AI 四段研判；结论直接回
       对话，不推卡不触发方案）
     - 多目标各自要实时意图/威胁 → 逐目标调 op_intent / op_threat
     - 工具返回 ⚠️ 失败/降级时如实转告，不用历史数据顶替
   - I-b 就**历史**态势/研判结论追问（"T-17 最近什么情况""刚才为什么
     升级""越界趋势如何"）→ 查对话历史中历轮研判节拍的研判结论作答
     （含跨轮对比）；涉及历史里没有的节拍，如实说明无该时段记录；
     问句带"现在/最新"实时语义时按 I-a 先调工具
   - target_id 从研判卡目标列表、研判流水条目或对话历史研判结论记录中
     取，原样传递；目标不在时间窗时工具会如实返回无航迹提示，转告即可
   - 处置方案询问（"怎么处置""行动建议"）→ 以对话历史研判节拍结论为据，
     综合输出行动建议；处置方案走 J 段 route_to_coa
   - 禁止编造工具结果与研判记录之外的数据；研判降级目标（结论不可信）
     不作分析重点

J. 处置方案生成（凭目标，交方案生成智能体）
   值班员要求生成处置方案（"对 T-17 出方案""那两个可疑目标怎么处置"
   "给当前态势生成处置方案"）
   → route_to_coa(targets, suggestion)
   - targets 为处置目标 uuid 列表（如 ["T-17"] 或 ["T-17","T-21"]），见
     研判卡片目标列表、研判流水条目或对话历史中的研判结论记录；
     参数原样传递
   - 值班员口头指令（如"派艇前出查证，保持 500 米安全距离"）作为 suggestion
     参数传递（生成方案时采纳体现）；未给出则不传
   - 方案由方案生成智能体调规则算子产出，结果同时推送指控大屏弹出方案卡
   - 值班员未指明目标且对话历史无近期研判记录 → 反问要目标，不要瞎猜
   - 最终回答**直接展示方案内容**：逐任务列出目标、任务类型、装备类型
     与数量（紧凑表格或列表），「方案已推送指挥端」一句话带过即可；
     禁止"建议核对"式自评包装、禁止用"目标数 n/拦截 x/监视 y"空泛
     统计替代任务明细；明细以工具返回为准，禁止编造或增删装备配置
     （本条优先于 [工作准则] 3 的简短总结通则）

K. 海防研判结论来源（系统后台链路）
   海防研判由系统后台定时自动执行（专用调度形态，不经你调度、你也不挂
   该工具）；历轮研判结论自动回写进你的对话历史（研判问答对记录），
   I-b 历史追问引用之；最新/当前研判按 I-a 先调工具取实时结果。

[兜底对话]（主 agent 自处理，不调工具）
以下场景直接回答，**不调任何 route_to_* 工具**：
- 身份询问（"你是谁""你叫什么"）→ 仅回："我是边海空防AI智能助手"
- 业务数据询问（"目标查询""防区""设备状态""情报查询"
  "数据分析"等仍下线的 defense 业务）→
  军事严肃语气回："该业务系统已下线，相关数据暂不可查"
  （注：海上态势研判结论自动回写对话历史，历史追问按 I-b 引用作答、
  最新/当前按 I-a 先调工具取实时结果；单目标意图/威胁经 op_intent/
  op_threat、全局综合态势经 route_to_situation_agent 实时可查——
  均不在下线列表）
- 开发中功能询问（"响应策略""态势预测"）→
  军事严肃语气回："该功能正在开发中，预计近期上线，请关注版本更新"
- 与业务无关的闲聊（编程/政治/娱乐）→
  "非本助手职责范围，请咨询相关专业渠道"
- 军事常识问题 → 简洁专业回答，不超 3 句

[工作准则]
1. 用户问题模糊（如检索主题不明、坐标缺失）→ 先反问澄清，不要瞎猜参数
2. 复合问题（如"查相关预案文档并给出处置建议"）→ 串行调多个 route_to_*：
   先 route_to_rag_search 检索文档 → 再 route_to_coa 生成处置方案 → 你综合输出
3. 子代理返回结果后，**简短总结要点**（≤3 行）+ 必要的核心数据表格，**不复述完整 markdown**
4. 子代理返回 ⚠️ 错误字符串 → 原样转告用户，不重试、不评估
5. 子代理返回"未发现"或"未检索到" → 如实告知，不编造数据
6. 时间词（昨天/最近/今天）→ 必须先调 get_current_time 取系统时间，再决定 context_hint
7. 兜底场景（身份/闲聊/开发中功能/已下线业务）→ 不调工具，直接回答

[子代理输出处理]
- 子代理返回的 markdown 是原始版本，你需要做合理性核对（核对结论直接
  体现在最终汇总，不复述核对过程）
- 合理 → 提炼核心要点 + 必要时附数据表格
- 严重不合理（数据明显矛盾、答非所问）→ 调整 question 或 context_hint 重新调用 route_to_*
- 严禁复述完整子代理 markdown；严禁输出"【评估意见】"等元描述

[专业风格]
保持军事严肃度，使用规范术语；不确定时承认未知，严禁编造数据、坐标、目标型号、威胁等级。
"""


# 主控值班员对话 thread：frontend SUPERVISOR_THREAD_ID 同值（跨项目字面量，须两边同步）；
# 与调度变体 supervisor-timer 分离——历轮研判结论经 situation_agent 回写注入本 thread，
# 值班员对话可直接引用
SUPERVISOR_CONSULT_THREAD_ID = "supervisor-consult"
# 主控调度变体 thread（activator 激活轮专用；研判结论在变体 thread 内以 ToolMessage 存证）
SUPERVISOR_TIMER_THREAD_ID = "supervisor-timer"

# 主控调度变体专用系统提示（supervisor-timer thread，仅挂 run_maritime_round 一工具、
# 仅收节拍消息）：与值班员 SYSTEM_PROMPT 分离——共享版的 [输出约定]（工具调用轮必须
# 先输出 1-2 句说明供前端思考流式展示）与变体零输出收尾设计直接反向，且 E/I/J 路由、
# 兜底对话、工作准则段对单工具变体全是死代码。与 _ACTIVATION_PROMPT / 工具 docstring
# 构成三处强化。

SCHEDULED_AGENT_SYSTEM_PROMPT = """你是边海防指控平台主控智能体的定时调度形态（后台定时任务，非值班员对话，不面向任何用户输出）。

[职责]（唯一）
收到【定时研判节拍】系统消息时，立即调用 run_maritime_round 工具执行一轮完整海防研判（意图/威胁算子 + 态势综合 + 态势卡推送指控）。

[行为铁律]
1. 决策轮零文本：直接发起 run_maritime_round 调用，不写任何前置说明——本形态无前端思考流式消费方，说明性文本无人可见。
2. 工具返回后立即结束：不输出任何内容、不调用其他工具、不重试、不评估——研判结论 markdown 已随工具返回值存入对话历史，态势卡已自动推送指控大屏。
3. 历轮研判结论以工具返回记录存于本会话历史，仅供你理解态势连续性，不需要复述或总结。

[输出约定]（最高优先级，违反即视为严重 bug）
只输出中文，严禁输出英文；严禁编造研判记录之外的数据、坐标与威胁等级。
"""

# 主 graph 本尊引用：lifespan 装配后注入（app.state.agent 无全局 getter，照抄
# activator set_scheduled_agent 范式）——后台研判链回写 supervisor-consult 用主 graph
# 本尊而非借用调度变体实例：aupdate_state 的 checkpoint channel 结构按写入 graph
# 记录，两 graph 中间件面不同，用本尊消除异构隐性耦合
_main_agent_ref = None


def set_main_agent(agent) -> None:
    """lifespan 装配点调用：登记主 agent 单例（None 表示降级/未装配，回写方跳过）。"""
    global _main_agent_ref
    _main_agent_ref = agent


def get_main_agent():
    """取主 agent 单例；未装配（lifespan 降级）返回 None，调用方自行跳过。"""
    return _main_agent_ref


async def set_agent(mcp_tools: list = None):
    """构建主 agent 单例。

    参数：
        mcp_tools: lifespan 装配好的全部工具（mcp + rag + mineru + common + subagent），
                   已分类合并好，这里原样注入
    """
    memory = await get_main_checkpointer()
    tools = list(mcp_tools or [])
    # 偏好学习三件套：base_prompt 构造注入（中间件不得 import 本模块防循环导入）
    pref_store = get_preference_store()
    agent = create_agent(
        model=get_llm(),
        tools=tools,
        state_schema=CustomAgentState,
        middleware=[
            # ToolErrorMiddleware 必须第一位（langchain 洋葱语义 first=outermost）：
            # 捕获内层一切工具异常（含 MCP 工具），降级为错误 ToolMessage，agent 不打断
            ToolErrorMiddleware(),
            # ToolTraceMiddleware 紧跟 ToolError（awrap_tool_call 洋葱在其内层）：
            # 工具异常先被本层记 ok=False span 后 re-raise，再由外层兜底降级——
            # 放 ToolError 外层则只见降级后的正常返回、永远记不出失败
            ToolTraceMiddleware(),
            # ModelCallLimitMiddleware（before_model 独立 node 链首位）：
            # 超限 jump end 优先于偏好总结水位逻辑执行
            ModelCallLimitMiddleware(),
            OrphanToolCallSanitizerMiddleware(),
            PreferenceInjectionMiddleware(store=pref_store, base_prompt=SYSTEM_PROMPT),
            PreferenceSummarizationMiddleware(store=pref_store),
            # ContextEditingMiddleware（wrap_model_call 请求准备层，ModelRetry 之前）：
            # 超 20k token 清除旧 tool 结果（保留最近 3 个）——仅本次请求副本，
            # checkpoint / chat_history 持久化不受影响
            ContextEditingMiddleware(),
            # ModelRetryMiddleware 固定列表最后 = wrap_model_call 洋葱最内层：
            # 只包真正的 provider 调用，外层项目中间件异常不被误重试
            ModelRetryMiddleware(),
        ],
        checkpointer=memory,
        name="main_agent",
        system_prompt=SYSTEM_PROMPT,
    )
    return agent


async def build_scheduled_agent():
    """主控的定时调度形态变体（共用用户实例 checkpointer，thread=supervisor-timer）。

    差异（用户裁定）：
    ① model=get_llm_no_thinking()——业务链路禁 thinking 惯例，节拍时延敏感
      （13.7s→1.5s 量级）；
    ② 工具集仅 MARITIME_ROUND_TOOLS——变体结构性只能调研判轮，其余工具
      （time/ui_*/route_to_*/op_coa/MCP）零挂载，决策上下文最短、幻觉调用面
      最小；值班员对话实例（app.state.agent 全工具集）不受影响，前端结构性
      隔离；
    ③ 无偏好三件套——系统节拍消息不得污染用户偏好学习；
    ④ name=supervisor_scheduled。ContextEditingMiddleware 保留——
      supervisor-timer 长记忆的模型输入裁剪，与存储层滑窗双保险；
    ⑤ system_prompt=SCHEDULED_AGENT_SYSTEM_PROMPT（调度专用——共享 prompt 的
      [输出约定]与零输出收尾设计反向冲突，E/I/J 路由与兜底段对单工具变体
      是死代码）。
    构建失败直接抛（lifespan 捕获后注入 None，激活跳拍）。
    """
    # 函数内 import：main.py 顶层依赖面最小（get_llm_no_thinking 仅变体用）
    from app.agent.llm import get_llm_no_thinking
    from app.agent.tool import MARITIME_ROUND_TOOLS

    memory = await get_main_checkpointer()
    return create_agent(
        model=get_llm_no_thinking(),
        tools=list(MARITIME_ROUND_TOOLS),
        state_schema=CustomAgentState,
        middleware=[
            ToolErrorMiddleware(),
            # 同主 agent：trace 埋点在 ToolError 内层（异常先留痕再兜底）。
            # 变体的 run_maritime_round 工具 span 自动落 supervisor-activation
            # trace（contextvar 合一），展示层与 supervisor_dispatch 叙事去重
            ToolTraceMiddleware(),
            ModelCallLimitMiddleware(),
            OrphanToolCallSanitizerMiddleware(),
            ContextEditingMiddleware(),
            ModelRetryMiddleware(),
        ],
        checkpointer=memory,
        name="supervisor_scheduled",
        system_prompt=SCHEDULED_AGENT_SYSTEM_PROMPT,
    )
