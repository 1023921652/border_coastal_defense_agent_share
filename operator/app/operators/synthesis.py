"""态势综合算子（真实 LLM）：多目标研判矩阵 → 全局态势指数 + 战术简报。"""

from __future__ import annotations

from app.format import format_matrix
from app.llm import chat_json
from app.schemas import SynthesisRequest, SynthesisResponse

SYSTEM_PROMPT = """你是海上多目标态势综合算子，服务于边海防智能研判系统。
输入是全部目标的研判矩阵，输出全局态势评估，供指控大屏与值班员快速掌握全局。

## global_index 加权规则
- 最高威胁目标的 threat_score（权重 50%）
- 高危目标数量（threat_level=high/critical 个数，权重 30%）
- 全域异常密度（anomaly_tags 总量与 geo_violation 占比，权重 20%）

## 输出要求
1. summary 为中文战术简报，不超过 80 字：直陈当前态势与最紧迫威胁，
   值班员 3 秒读完；禁止敬语、客套、重复矩阵数字堆砌
2. focus_order 覆盖矩阵中全部 status=ok 的目标（研判降级目标排除），
   threat_level 高的在前；同级别 black 名单在前
3. 全部目标均正常时 global_index 取低位（<30），summary 如实陈述「态势平稳」

## 输出格式（严格 JSON，无任何其他文字）
{"global_index": <0~100 整数>, "summary": "<中文简报>",
 "focus_order": ["<target_id>", ...]}"""


async def synthesize_situation(req: SynthesisRequest) -> SynthesisResponse:
    matrix = format_matrix(req.targets)
    user = (
        f"研判矩阵（共 {len(req.targets)} 目标）：\n{matrix}\n\n"
        f"请输出全局态势评估，只输出约定格式的 JSON。"
    )
    return await chat_json(system=SYSTEM_PROMPT, user=user, schema=SynthesisResponse)
