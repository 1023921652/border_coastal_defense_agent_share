"""指控平台推送接口请求模型（POST /api/v3/simulation/card|coa-result）。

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
    """方案结果推送体：成功帧含 md（card 摘要可选），error 帧含 error。"""

    model_config = ConfigDict(extra="allow")

    situation_id: str
    md: Optional[str] = None
    error: Optional[str] = None
    card: Optional[dict] = None

    @model_validator(mode="after")
    def _md_or_error(self) -> "CoaResultPush":
        """md 与 error 必须恰给其一：都缺前端无法渲染，都给语义矛盾。"""
        if (self.md is None) == (self.error is None):
            raise ValueError("md 与 error 必须二选一")
        return self
