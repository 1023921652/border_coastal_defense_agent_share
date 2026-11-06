"""指控平台推送接口请求模型（POST /api/v1/c2/card|coa-result|report-result）。

端点职责是把帧搬入 state 非业务校验：只钉住路由/分流必需的最小字段，
其余字段 extra="allow" 容忍研判链/方案链的卡片字段演进（targets/synthesis/
degraded_targets/type 等全透传）。
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, model_validator


class SituationCardPush(BaseModel):
    """态势卡推送体（maritime 研判链每轮裸 card dict）。"""

    model_config = ConfigDict(extra="allow")

    situation_id: str
    priority: str
    headline: str


class CoaResultPush(BaseModel):
    """方案结果推送体：成功帧含 structured（targets-only 下发载荷，card
    摘要可选），error 帧含 error。

    structured / override 为结构化处置指令透传字段：
    - structured：coa_agent 生成的 targets-only 下发载荷（CoaStructuredOutput）
    - override：指挥员修改后指令（同行覆盖 coa_override_json 后随帧刷新大屏）
    override 可空（未修改时）；extra=allow 容忍字段演进。

    source 标识帧来源，前端据此决定是否自动弹方案模态框：
    - "generate"：新生成（admin 按钮 / 值班员对话入口）→ 自动弹
    - "override"：PUT 回写后的刷新帧 → 不重弹（用户刚主动关框）
    """

    model_config = ConfigDict(extra="allow")

    situation_id: str
    error: Optional[str] = None
    card: Optional[dict] = None
    structured: Optional[dict] = None
    override: Optional[dict] = None
    source: Optional[str] = None

    @model_validator(mode="after")
    def _structured_or_error(self) -> "CoaResultPush":
        """structured 与 error 必须恰给其一：都缺前端无法渲染，都给语义矛盾。"""
        if (self.structured is None) == (self.error is None):
            raise ValueError("structured 与 error 必须二选一")
        return self


class ReportResultPush(BaseModel):
    """任务简报推送体（任务终结链路）：成功帧含 md（card 摘要可选），
    error 帧含 error——语义与 CoaResultPush 一致（md/error 恰给其一）。

    card 为关联态势卡摘要（priority/headline/generated_at/targets 四字段，
    由 report service 组装）；source 标识帧来源，前端据此决定是否自动弹
    简报模态框（当前恒 "generate"）。
    """

    model_config = ConfigDict(extra="allow")

    situation_id: str
    md: Optional[str] = None
    error: Optional[str] = None
    card: Optional[dict] = None
    source: Optional[str] = None

    @model_validator(mode="after")
    def _md_or_error(self) -> "ReportResultPush":
        """md 与 error 必须恰给其一（同 CoaResultPush）。"""
        if (self.md is None) == (self.error is None):
            raise ValueError("md 与 error 必须二选一")
        return self
