"""指控平台推送接口请求模型（POST /api/v1/c2/situation|coa-result|report-result）。

端点职责是把帧搬入 state 非业务校验：只钉住路由/分流必需的最小字段，
其余字段 extra="allow" 容忍研判链/方案链的卡片字段演进（targets/synthesis/
degradedTargets/type 等全透传）。校验失败 422 → 信封 40001。
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

_DATETIME_FMT = "%Y-%m-%d %H:%M:%S"


def _check_datetime(value: str) -> str:
    """createTime 统一校验：YYYY-MM-DD HH:MM:SS 表格格式（北京时间）。"""
    from datetime import datetime

    try:
        datetime.strptime(value, _DATETIME_FMT)
    except ValueError as e:
        raise ValueError(f"createTime 须为 {_DATETIME_FMT} 格式") from e
    return value


class SituationCardPush(BaseModel):
    """态势卡推送体（maritime 研判链每轮，接口文档 V1.0 3.1.5）。

    必填钉 situationId/headline/createTime/targets/synthesis/degradedTargets
    （3.1.4 表格必填列全为「是」）；targets/synthesis/degradedTargets 内部
    结构透传不校验（extra=allow 容忍卡片字段演进）。
    """

    model_config = ConfigDict(extra="allow")

    situationId: str = Field(min_length=1, max_length=4, pattern=r"^[0-9]+$")
    headline: str = Field(min_length=1, max_length=60)
    createTime: str
    targets: list = Field(min_length=1, description="目标属性/意图/威胁数组（3.1.5）")
    synthesis: dict = Field(description="综合态势算子输出 + aiAssess")
    degradedTargets: list = Field(description="本轮研判降级目标清单（可为空）")

    @model_validator(mode="after")
    def _check_sid_and_time(self) -> "SituationCardPush":
        """situationId 1~9999 循环取号口径 + createTime 表格格式。"""
        if not 1 <= int(self.situationId) <= 9999:
            raise ValueError("situationId 须为 1~9999 纯数字")
        _check_datetime(self.createTime)
        return self


class CoaResultPush(BaseModel):
    """方案结果推送体（接口文档 V1.0 3.3.4：算子 generate_defense_plan 7.3
    原文六键直推）。

    成功帧七键完整（headline + summary/targetPlans/timeline/resourceUsage/
    planText 由算子输出透传）；error 帧仅 situationId+error（自有扩展）。
    source 标识帧来源，前端据此决定是否自动弹方案模态框（"generate" 自动弹 /
    "override" 不重弹）。situationId 同 3.1.4 口径：1~9999 纯数字。
    """

    model_config = ConfigDict(extra="allow")

    situationId: str = Field(min_length=1, max_length=4, pattern=r"^[0-9]+$")
    headline: Optional[str] = None
    error: Optional[str] = None
    summary: Optional[dict] = None
    targetPlans: Optional[list] = None
    timeline: Optional[list] = None
    resourceUsage: Optional[list] = None
    planText: Optional[str] = None
    source: Optional[str] = None

    @model_validator(mode="after")
    def _payload_or_error(self) -> "CoaResultPush":
        """error 与方案六键互斥；成功帧 headline 必填非空（3.3.4 必填列）。"""
        if not 1 <= int(self.situationId) <= 9999:
            raise ValueError("situationId 须为 1~9999 纯数字")
        if self.error is not None:
            if any(
                v is not None
                for v in (self.summary, self.targetPlans, self.timeline,
                          self.resourceUsage, self.planText)
            ):
                raise ValueError("error 帧不得携带方案字段")
            return self
        for name in ("summary", "targetPlans", "timeline", "resourceUsage", "planText"):
            if getattr(self, name) is None:
                raise ValueError(f"成功帧缺少方案字段 {name}")
        if not self.headline:
            raise ValueError("成功帧缺少 headline")
        return self


class ReportResultPush(BaseModel):
    """任务简报推送体（任务终结链路，接口文档 V1.0 3.2.4）：成功帧含 md，
    error 帧含 error——md/error 恰给其一；source 必填（"generate" 首次生成）。
    taskId 关联任务表（指控下发时携带）。"""

    model_config = ConfigDict(extra="allow")

    taskId: str = Field(min_length=1, max_length=64)
    md: Optional[str] = None
    error: Optional[str] = None
    source: str = Field(min_length=1, description='帧来源（"generate"=首次生成）')

    @model_validator(mode="after")
    def _md_or_error(self) -> "ReportResultPush":
        """md 与 error 必须恰给其一（同旧语义，键换 taskId）。"""
        if (self.md is None) == (self.error is None):
            raise ValueError("md 与 error 必须二选一")
        return self
