"""实时语音对话异常体系。

分层：VoiceError 基类 → 流级（AsrError/TtsError）+ 会话级（SessionConflictError/StateError）。
流级异常在 session 内被捕获降级（不终结会话），会话级异常终结会话。
"""


class VoiceError(Exception):
    """语音会话基类。"""


class AsrError(VoiceError):
    """ASR 流错误（SDK 连接/识别失败）。可尝试重建流恢复。"""


class TtsError(VoiceError):
    """TTS 流错误。降级为纯文本回复（agent 文本流不受影响）。"""


class SessionConflictError(VoiceError):
    """同用户已存在进行中的语音会话（互斥信号量被占）。"""


class StateError(VoiceError):
    """状态机非法转移（内部 bug 防御）。"""
