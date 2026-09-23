"""jieba 分词封装（含失败 fallback）。

设计：
- 单进程 module-level 单例（jieba 全局）
- lifespan 启动期 warmup() 预加载词典（防首次请求 ~1s 延迟）
- 失败 fallback 正则切分（与原 history.py:_extract_keywords 同款）
- 长文本截断 5000 字防 OOM
- 过滤：长度≥2、去停用词、去纯数字标点
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# jieba 单例（首次 tokenize 触发懒加载；warmup 主动触发）
_jieba = None
_initialized = False

# 简易停用词表（高频虚词；jieba 自身分词后过滤）
_STOPWORDS: frozenset[str] = frozenset({
    "的", "了", "是", "在", "我", "有", "和", "就", "不", "人", "都", "一",
    "一个", "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没",
    "看", "好", "自己", "这", "那", "它", "他", "她", "与", "及", "或", "但是",
    "因为", "所以", "如果", "虽然", "不过", "可以", "这个", "那个", "什么",
    "怎么", "这样", "那样",
    # 英文常见
    "the", "a", "an", "is", "are", "was", "were", "of", "to", "in", "on",
    "and", "or", "but", "for", "with", "by", "at", "from",
})

# fallback：正则切分（中文连续 + 英文/数字连续）
_FALLBACK_PATTERN = re.compile(
    r"[\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9_]+"
)

# 入参文本最大长度（防 jieba 长 T 长解析 OOM）
_MAX_TEXT_LEN = 5000


def warmup() -> None:
    """lifespan 启动期调用：预加载 jieba 词典。

    失败仅 WARN 不抛（运行期首次 tokenize 会触发 lazy init，仍可工作）。
    """
    global _jieba, _initialized
    if _initialized:
        return
    try:
        import jieba
        jieba.initialize()
        _jieba = jieba
        _initialized = True
        logger.info("jieba warmed up (vocab loaded)")
    except Exception as e:
        logger.warning("jieba warmup failed (fallback to regex): %s", e)


def tokenize(text: str) -> list[str]:
    """jieba 切词 + 过滤。

    返回值：去重保序的关键词列表（每项长度 2-64，非停用词，非纯数字标点）。

    失败 fallback：正则切分（中文连续 / 英文连续）取前 8 个。
    """
    if not text or not isinstance(text, str):
        return []

    sample = text[:_MAX_TEXT_LEN]

    try:
        if not _initialized:
            warmup()
        if _jieba is None:
            raise RuntimeError("jieba module not available")
        words = _jieba.lcut(sample)
    except Exception as e:
        logger.warning("jieba tokenize failed, fallback to regex: %s", e)
        return _fallback_tokenize(sample)

    # 过滤：长度≥2、非停用词、非纯空白标点、非纯数字
    seen: set[str] = set()
    result: list[str] = []
    for w in words:
        w = w.strip()
        if len(w) < 2 or len(w) > 64:
            continue
        if w in _STOPWORDS:
            continue
        if w.isdigit():
            continue
        # 至少含一个字母/汉字
        if not _FALLBACK_PATTERN.fullmatch(w):
            continue
        if w in seen:
            continue
        seen.add(w)
        result.append(w)
    return result


def _fallback_tokenize(text: str) -> list[str]:
    """正则切分兜底（与原 history.py:_extract_keywords 同款算法）。"""
    if not text:
        return []
    matches = _FALLBACK_PATTERN.findall(text[:500])
    seen: set[str] = set()
    result: list[str] = []
    for w in matches:
        if len(w) < 2 or w.lower() in _STOPWORDS:
            continue
        if w in seen:
            continue
        seen.add(w)
        result.append(w)
        if len(result) >= 8:
            break
    return result
