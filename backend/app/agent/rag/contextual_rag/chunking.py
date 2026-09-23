"""句群切分：把段落列表按滑动窗口合成 child chunks。

每个 chunk 包含 window_size 个段落，窗口每次前进 step 段。
当 window_size == step 时窗口不重叠；< 时重叠；> 时跳过部分段落。

min_chars > 0 时启用「最小字符数」约束：
- 当前窗口 char_count < min_chars → 向后多吃 paragraph 直到达标或没段可吃
- 末尾 chunk 若仍 < min_chars → 合并到前一个 chunk（依赖 _join_suffix 保证的尾标点不变量）
- min_chars=0（默认）保持原行为

与 app.agent.rag.document_rag.chunking 内容一致；为保持 contextual_rag 自包含而复制。
"""
from __future__ import annotations


def _join_suffix(s: str) -> str:
    """段落末尾标点归一化：已带「。！？'」直接返回，否则补「。」。"""
    return s if s.endswith(("。", "！", "？", "‘", "’")) else s + "。"


def chunk_by_sentences(
    paragraphs: list[str],
    window_size: int = 3,
    step: int = 3,
    min_chars: int = 0,
) -> list[str]:
    """把段落列表按窗口合成 chunk 文本。

    - 段落末尾若已带中文标点（。！？'）则直接拼接，否则补"。"
    - 窗口滑出末尾即停止（最后一段如果切不齐完整 window 就停）
    - min_chars > 0 时：短窗口向后扩窗；末尾 chunk 太短合并到前一个
    """
    chunks: list[str] = []
    n = len(paragraphs)
    if n == 0:
        return chunks

    for i in range(0, n, step):
        end = i + window_size
        window = list(paragraphs[i:end])
        chunk_text = "".join(_join_suffix(s) for s in window)

        # 向后扩窗：char_count < min_chars 时多吃下一段，直到达标或没段可吃
        if min_chars > 0:
            while len(chunk_text) < min_chars and end < n:
                window.append(paragraphs[end])
                chunk_text = "".join(_join_suffix(s) for s in window)
                end += 1

        chunks.append(chunk_text)
        if end >= n:
            break

    # 末尾 chunk 太短：合并到前一个
    # 依赖不变量：_join_suffix 保证每段结尾一定是「。！？'」之一，故 chunk 间直接拼接在标点层面安全
    if min_chars > 0 and len(chunks) >= 2:
        while len(chunks) >= 2 and len(chunks[-1]) < min_chars:
            back = chunks.pop()
            chunks[-1] = chunks[-1] + back

    return chunks
