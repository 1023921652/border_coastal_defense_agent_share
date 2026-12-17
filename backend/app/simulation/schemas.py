"""指控平台推送接口请求模型（POST /api/v1/c2/situation|coa-result|report-result）。

端点职责是把帧搬入 state 非业务校验：只钉住路由/分流必需的最小字段，
其余字段 extra="allow" 容忍研判链/方案链的卡片字段演进（targets/synthesis/
degradedTargets/type 等全透传）。校验失败 422 → 信封 40001。
"""

from __future__ import annotations

from typing import Annotated, Literal, Optional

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


class EquipmentPush(BaseModel):
    """任务装备清单项（7.3：equipmentType 中文名 / equipmentTypeCode=知识库
    uid 类编码原样 / domain 适战域 / quantity≥1）。"""

    equipmentType: str = Field(min_length=1)
    equipmentTypeCode: str = Field(min_length=1)
    domain: Literal["air", "surface"]
    quantity: int = Field(ge=1)


class TargetPlanPush(BaseModel):
    """任务项（7.3 tasks[] 契约；与算子输出 / coa-post body / override 落库
    四处同构）。"""

    targetUuids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        min_length=1, description="目标 uuid（组任务多元素）"
    )
    taskType: Literal["monitor", "soft kill", "intercept", "none"]
    taskTypeLabel: str = Field(min_length=1)
    planText: str = Field(min_length=1)
    equipments: list[EquipmentPush] = Field(default_factory=list)


class CoaResultPush(BaseModel):
    """方案结果推送体（接口文档 3.3：三键帧 {situationId, headline,
    targetPlans}）。

    成功帧三键（targetPlans 任务项 7.3 结构逐项校验——不合规 422→40001）；
    error 帧仅 situationId+error（自有扩展）。端点幂等：同内容帧重推不重复
    入 events（state 层比对短路）。situationId 同 3.1.4 口径：1~9999 纯数字。
    """

    model_config = ConfigDict(extra="allow")

    situationId: str = Field(min_length=1, max_length=4, pattern=r"^[0-9]+$")
    headline: Optional[str] = None
    error: Optional[str] = None
    targetPlans: Optional[list[TargetPlanPush]] = None

    @model_validator(mode="after")
    def _payload_or_error(self) -> "CoaResultPush":
        """error 与方案字段互斥；成功帧 headline + targetPlans 必填非空。"""
        if not 1 <= int(self.situationId) <= 9999:
            raise ValueError("situationId 须为 1~9999 纯数字")
        if self.error is not None:
            if self.targetPlans is not None or self.headline is not None:
                raise ValueError("error 帧不得携带方案字段")
            return self
        if self.targetPlans is None or not self.targetPlans:
            raise ValueError("成功帧缺少 targetPlans")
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
