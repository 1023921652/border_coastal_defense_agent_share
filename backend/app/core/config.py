"""全局配置：所有业务参数集中走 pydantic-settings。

设计：
- `BaseSettings` 自动从 `os.environ` + `.env` 加载（前者优先），类型严格校验。
- `case_sensitive=False` 让 `RAG_SEARCH_LIMIT` 自动映射到 `rag_search_limit`。
- 第三方库（LangSmith/Tavily/langchain-deepseek/langchain-openai）内部直接读
  `os.environ`，BaseSettings 不会回写；因此模块顶部仍保留一次 `load_dotenv(".env")`
  把这些第三方 env 灌入 `os.environ`，业务字段则不经过 os.environ 直接由 Settings 提供。

生产环境优先级（高 → 低）：
1. 进程 env（k8s ConfigMap/Secret 注入 os.environ）
2. `.env` 文件（本地 dev 用；生产不挂载）
3. 字段默认值（代码兜底）
"""
from __future__ import annotations

from typing import Annotated, Optional

from dotenv import load_dotenv
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# 模块顶部先 load：保证任何 `from app.core.config import settings` 链路
# 触发 Settings() 实例化时，`.env` 已入 os.environ（BaseSettings 会读 os.environ）
load_dotenv(".env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env 里多余字段不报错（兼容 LangSmith 等第三方 env）
        case_sensitive=False,  # ENV_VAR 大小写不敏感
    )

    # ============ 环境 ============
    env: str = "dev"  # dev / prod（dev 模式 lifespan 自动 create_all）

    # ============ Agent 路由模式（v2.1 Supervisor-only 改造）============
    # supervisor（默认，新）：主 agent 仅挂 6 工具（time + 5 route_to_*），其余下沉子代理
    # flat（旧，回退用）：全部工具挂主 agent（兼容回退；通过 AGENT_ROUTING_MODE=flat env 切换）
    agent_routing_mode: str = "supervisor"

    # ============ MySQL ============
    database_url: str = "mysql+aiomysql://root:root@localhost:3306/rbac?charset=utf8mb4"
    db_echo: bool = False

    # ============ Redis ============
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_max_connections: int = 100
    redis_health_check_interval: int = 30
    redis_checkpoint_ttl_minutes: int = 43200

    # ============ Redis Checkpointer 命名空间（v1.0 改造）============
    # 主 agent Redis checkpoint 命名空间（替换旧 redis_checkpoint_prefix）
    # Redis 实际 key 形如：{namespace}:checkpoint_write / {namespace}:checkpoints 等
    redis_checkpoint_namespace_main: str = "checkpoints:mainagent:main"

    # 子代理 Redis checkpointer 开关
    # False（默认，prod 安全）：4 个 LLM 子代理全部 checkpointer=None（无状态，零 Redis 写入）
    # True（dev/测试用）：每个子代理独立 namespace 的 AsyncRedisSaver
    # 切换需重启 pod（pydantic-settings 启动期一次性加载）
    subagent_checkpointer_enabled: bool = True

    # ============ JWT ============
    jwt_secret: str = "change-me-in-prod"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # ============ Auth 安全 ============
    email_verification_required: bool = False  # True 时未验证邮箱不能登录
    password_reset_token_ttl_minutes: int = 15
    email_verification_token_ttl_hours: int = 24
    invitation_ttl_days: int = 7

    # ============ Auth 限流 ============
    rate_limit_login_per_minute: int = 20
    rate_limit_register_per_minute: int = 5
    rate_limit_password_reset_per_minute: int = 3
    rate_limit_email_verify_per_minute: int = 3

    # ============ 业务限流（RAG / chat / 默认）============
    rate_limit_ingest_per_min: int = 10
    rate_limit_search_per_min: int = 60
    rate_limit_chat_per_min: int = 120
    rate_limit_default_per_min: int = 240
    rate_limit_redis_uri: Optional[str] = None  # 多 pod 部署用共享 Redis backend

    # ============ 并发治理 ============
    llm_max_concurrency: int = 16
    milvus_insert_concurrency: int = 4

    # ============ LLM provider ============
    llm_provider: str = "deepseek"  # deepseek / dashscope / token_plan
    # DeepSeek
    deepseek_api_key: str = ""  # env DEEPSEEK_API_KEY 同名自动命中
    deepseek_model_name: str = "deepseek-chat"
    deepseek_temperature: float = 0.0
    # DashScope（Qwen）
    dashscope_api_key: Optional[str] = None
    dashscope_base_url: str = (
        "https://ws-oi8z1umy0fuyv6if.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )
    dashscope_model_name: str = "qwen3.6-plus"
    dashscope_temperature: float = 0.0
    # token-plan 千问 AI 平台（Qwen，OpenAI 兼容专属 MaaS 端点，key 独立于 dashscope）
    token_plan_api_key: str = ""
    token_plan_base_url: str = (
        "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )
    token_plan_model_name: str = "qwen3.7-plus"  # 平台无 qwen3.6-plus；plus 系在售版本
    token_plan_temperature: float = 0.0
    # 智谱 bigmodel（glm，OpenAI 兼容 coding 端点，key 独立）
    bigmodel_api_key: str = ""  # env BIGMODEL_API_KEY 同名自动命中
    bigmodel_base_url: str = "https://open.bigmodel.cn/api/coding/paas/v4"
    bigmodel_model_name: str = "glm-5.3-flash"
    bigmodel_temperature: float = 0.0

    # ============ Voice 实时语音对话（dashscope SDK 流式 ASR/TTS）============
    # ASR 走 wss 流式（Recognition），TTS 走 SpeechSynthesizer v2 streaming_call
    # api_key 复用 dashscope_api_key；dashscope_base_url 是私有化 MaaS HTTP 端点，
    # 与 SDK 的 wss 通道（wss://dashscope.aliyuncs.com/api-ws/v1/inference）无关
    voice_tts_voice: str = "longanfengyue"  # longan* 音色体系（qwen-audio-3.0-tts-flash 专用）
    voice_asr_model: str = "qwen-audio-3.0-asr-flash-streaming"
    voice_tts_model: str = "qwen-audio-3.0-tts-flash"
    # 全局并发语音会话上限（进程级 Semaphore，防 dashscope 并发连接打爆）
    voice_max_concurrent_sessions: int = 8
    # 单会话硬超时（秒）；实际取 min(此值, token 剩余寿命)
    voice_max_session_duration_sec: int = 1800
    # barge-in 判定阈值：SPEAKING/THINKING 态 asr-partial 有效字数（CJK 逐字 +
    # 英文逐字母）≥ 此值才触发打断。默认 1（单音节「停」即打断；回声误触由
    # voice_echo_guard_enabled 防御）。误触多时调回 2
    voice_barge_in_min_chars: int = 5
    # 回声防御：ASR 文本命中本 turn 已喂 TTS 内容时拦截（防外放 AEC 残留导致
    # 自打断 / agent 自问自答）。误伤（用户复述 agent 话被吞）时置 false
    voice_echo_guard_enabled: bool = False
    # 回声判定最小归一化长度：< 此长度的 ASR 文本不做 echo 子串匹配直接放行。
    # 单字（如「停」）是数百字播报文本子串的概率极高，无门槛会把用户打断语
    # 全吞（间歇性打不断主因）；真回声片段 ≥2 字才有区分度
    voice_echo_min_chars: int = 2
    # ASR 断句静音时长（毫秒），DashScope VAD 参数
    voice_asr_max_sentence_silence_ms: int = 1300

    # ============ Chat API ============
    default_model: str = "deepseek-chat"
    # 思考过程流式开关：True 时 SSE delta 增发 thinking 字段（中间轮调用原因说明 +
    # 最终轮生成过程预览），False 完全回退旧行为（无 thinking 字段，文本全进 content）。
    # 灰度安全阀：出问题改 env CHAT_THINKING_STREAM_ENABLED=false 重启即回退
    chat_thinking_stream_enabled: bool = True
    # NoDecode 让 EnvSettingsSource 不做 JSON 解析，交给 field_validator 处理 CSV 字符串
    known_models: Annotated[list[str], NoDecode] = ["deepseek-chat", "deepseek-reasoner"]

    # ============ Chat History（会话历史持久化 + 文件 + 熔断 + 导出 + 搜索）============
    # 每企业每用户每会话一目录：{root}/enterprise-{eid}/user-{uid}/{thread_id}/
    chat_history_root: str = "./app/data/chat_history"
    # 文件落盘总开关（False 时只写 MySQL，不写 .jsonl/.manifest）
    chat_history_file_enabled: bool = True
    # 文件 IO 熔断：连续失败 N 次后开路 ttl_sec 秒
    chat_history_file_cb_threshold: int = 5
    chat_history_file_cb_ttl_sec: int = 60
    # 批量导出上限（防超大 zip 撑爆内存）
    chat_history_export_max_sessions: int = 100
    chat_history_export_max_bytes: int = 104857600  # 100MB
    # 单条消息正文截断（content_text；raw_payload 完整保留）
    # MySQL TEXT 列实际有效上限 65535 字节，留余量到 65000
    chat_history_message_text_max_bytes: int = 65000
    # 搜索默认分页
    chat_history_search_default_page_size: int = 50

    # ============ Chat Assets（图片资产存储）============
    # 资产根目录（独立于 chat_history_root，便于单独挂 PVC 或切 S3 Backend）
    chat_assets_root: str = "./app/data/chat_history/assets"
    # 单文件大小上限（10MB；防 base64 inline 与恶意大图）
    chat_asset_max_size_bytes: int = 10 * 1024 * 1024
    # 缩略图尺寸（上传时同步生成，避免运行时按需阻塞）
    chat_asset_thumb_small: tuple[int, int] = (200, 200)
    chat_asset_thumb_large: tuple[int, int] = (800, 800)
    # 缩略图 JPEG 质量
    chat_asset_thumb_quality: int = 85
    # 单用户配额（500MB；超限拒绝上传，提示用户清理历史）
    chat_asset_user_quota_bytes: int = 500 * 1024 * 1024
    # 孤儿资产 GC 阈值（上传后未绑定 message_uuid 超过此小时数视为孤儿，可清理）
    chat_asset_orphan_threshold_hours: int = 24
    # GC 任务执行间隔（秒；Phase 8 lifespan 接入）
    chat_asset_gc_interval_sec: int = 3600
    # 允许的 mime 白名单（同时用 magic bytes 二次校验）
    chat_asset_allowed_mimes: list[str] = ["image/jpeg", "image/png", "image/webp", "image/gif"]
    # 限流（每用户）
    rate_limit_asset_upload_per_min: int = 30
    rate_limit_asset_download_per_min: int = 200
    rate_limit_asset_delete_per_min: int = 10

    # ============ 消息系统（Notifications）============
    # 双阶段 GC：read → archived（默认 7 天）→ 物理删除（默认 30 天）
    # critical 不归档，必须用户主动 mark_read 后才进入归档候选
    notif_archive_after_days: int = 7
    notif_purge_after_days: int = 30
    # GC 单批处理条数（避免锁表）
    notif_gc_batch_size: int = 500
    # GC 循环间隔（秒；archive 每 5min / purge 每 30min 在 lifespan 实现）
    notif_gc_interval_sec: int = 300
    # 运维通知（ops category：基础设施异常 + 后端 500）冷却窗口（秒）：
    # 同一冷却 key 窗口内只发首条，后续抑制并聚合计数到下一条的 body
    notif_ops_cooldown_sec: int = 600

    # ============ MinerU 文档一致性 GC ============
    # MySQL mineru_documents 为真相源，周期清理 FS raw_files 与 Milvus 双集合中的孤儿
    # 循环间隔（秒；<=0 禁用）
    mineru_doc_gc_interval_sec: int = 6 * 3600
    # FS 目录 mtime 宽限期（小时）：在途入库 MySQL 最后写，新目录先观察再删
    mineru_doc_gc_grace_hours: int = 24
    # 限流（每用户）
    rate_limit_notif_list_per_min: int = 60
    rate_limit_notif_markread_per_min: int = 60
    rate_limit_notif_stream_per_min: int = 10
    # 客户端发起通知（POST /v1/notifications）的限流；
    # info/success 也走此路径（全量持久化），放宽到 60 防表单校验等高频场景误限
    rate_limit_notif_create_per_min: int = 60

    # ============ Token 用量统计（app/agent/llm/token_usage/）============
    # 总开关：关闭后 usage_scope 零开销直通（不创建 handler / 不上报）
    token_usage_enabled: bool = True
    # 内存增量 flush 进 token_usages 表的周期（秒）
    token_usage_flush_interval_sec: float = 30.0
    # 孤儿行 GC 周期（秒）：清理 user 已退出企业/被硬删的残留用量行（日行永久保留）
    token_usage_orphan_gc_interval_sec: float = 86400.0

    @field_validator("known_models", mode="before")
    @classmethod
    def _split_csv(cls, v):
        """支持 `KNOWN_MODELS=a,b,c` 逗号分隔字符串解析为 list。"""
        if isinstance(v, str):
            return [m.strip() for m in v.split(",") if m.strip()]
        return v

    # ============ Embedding（DashScope text-embedding-v4）============
    embedding_api_key: Optional[str] = None
    embedding_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    embedding_model_name: str = "text-embedding-v4"
    embedding_vector_dim: int = 2048

    # ============ Milvus ============
    milvus_uri: str = "http://localhost:19530"
    milvus_token: str = "root:Milvus"

    # ============ Document RAG ============
    rag_chapter_coll: str = "chapter_collection"
    rag_sentence_coll: str = "sentence_collection"
    rag_chunk_window_size: int = 3
    rag_chunk_step: int = 3
    rag_search_limit: int = 50
    rag_char_count_threshold: int = 10000
    rag_top_docs: int = 2
    rag_top_chapters: int = 2
    # dense 检索文档级相关性阈值（0=不过滤；HNSW 相似度域 [0,1]，
    # 实测信号≈0.505、无关噪声≤0.364，建议 0.40）
    rag_dense_score_threshold: float = Field(0.0, ge=0.0, le=1.0)
    # BM25 检索文档级阈值（0=不过滤；BM25 分数无上界，独立调参）
    rag_bm25_score_threshold: float = Field(0.0, ge=0.0)
    rag_max_subqueries: int = 4
    rag_index_type: str = "HNSW"
    rag_index_hnsw_m: int = 16
    rag_index_hnsw_ef: int = 500
    rag_consistency_level: str = "Bounded"
    rag_default_language: str = "chinese"
    rag_bm25_search_limit: int = 50

    # ============ Contextual RAG（独立 env 前缀 CONTEXTUAL_RAG_）============
    contextual_rag_chapter_coll: str = "contextual_chapter_collection"
    contextual_rag_sentence_coll: str = "contextual_sentence_collection"
    contextual_rag_chunk_window_size: int = 2
    contextual_rag_chunk_step: int = 1
    contextual_rag_search_limit: int = 50
    contextual_rag_char_count_threshold: int = 200
    contextual_rag_top_docs: int = 3
    contextual_rag_top_chapters: int = 2
    contextual_rag_max_subqueries: int = 4
    contextual_rag_bm25_search_limit: int = 50

    # ============ MinerU ============
    # connect	建立连接阶段	客户端与 mineru_base_url 服务器完成 TCP 三次握手（以及 HTTPS 的 TLS 握手）的最大等待时间。如果服务器 IP 不通或端口未开，超过此时间会报连接超时。
    # read	等待响应数据阶段	客户端已经发送完请求，正在等待服务器返回响应体（Response Body）数据的最大时间。如果 MinerU 服务处理任务很慢（比如解析大文件），超过此时间会报读取超时。
    # write	发送请求体阶段	客户端向服务器上传数据（如 POST 请求的附件/表单）的最大允许时间。如果上传的 PDF 文件非常大，网络上行带宽不足，超过此时间会报写入超时。
    # pool	连接池等待阶段	从 httpx 内置的连接池中获取一个空闲可用连接的最大等待时间。如果并发请求数超过连接池上限，且所有连接都被占用，新请求就需要排队，超过此时间会报连接池超时。
    mineru_base_url: str = "http://localhost:8001"
    mineru_request_timeout_sec: int = 300
    mineru_connect_timeout_sec: int = 10
    mineru_max_retries: int = 2
    mineru_backoff_initial_sec: float = 2.0
    mineru_lang_list_csv: str = "ch"
    mineru_backend: str = "pipeline"  # pipeline | vlm | hybrid（MinerU /file_parse 的 backend 参数）
    mineru_raw_files_dir: str = "./app/data/documents"
    # 内部*4也就是200M
    mineru_max_upload_bytes: int = 50 * 1024 * 1024
    mineru_parse_concurrency: int = 2
    mineru_task_ttl_sec: int = 86400

    # ============ MinerU RAG collections ============
    mineru_rag_chapter_coll: str = "mineru_chapter_collection"
    mineru_rag_sentence_coll: str = "mineru_sentence_collection"
    # 章节最短字符数：adapter 合并过短 chapter 的阈值（0 = 不合并，向后兼容）
    mineru_min_chapter_chars: int = 500
    # chunk 最小字符数：chunk_by_sentences 向后扩窗 / 末尾合并的阈值（仅 mineru_rag 使用）
    mineru_min_chunk_chars: int = 200

    # ============ MinerU 限流 ============
    rate_limit_parse_per_min: int = 5
    rate_limit_mineru_ingest_per_min: int = 5
    rate_limit_mineru_async_per_min: int = 10
    rate_limit_mineru_search_per_min: int = 30

    # ============ NebulaGraph（graph_rag 战术知识图谱）============
    # 唯一配置入口：graph_rag 子包零本地 config，全部从这里取。
    # 连接
    nebula_graph_host: str = Field("192.168.139.45", min_length=1)
    nebula_graph_port: int = Field(9669, ge=1, le=65535)
    nebula_graph_user: str = Field("root", min_length=1)
    nebula_graph_password: str = Field("nebula", min_length=1)
    # 图空间名（进 nGQL DDL，pattern 防注入）
    graph_rag_space: str = Field(
        "bcd_graph_rag", pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$"
    )
    # 连接池 / 超时
    graph_rag_connect_timeout_ms: int = Field(3000, ge=100, le=60000)
    graph_rag_execute_timeout_ms: int = Field(10000, ge=100, le=120000)
    graph_rag_max_conn_per_addr: int = Field(10, ge=1, le=64)
    # 检索深度（进 nGQL 变长路径，约束保证不可能注入）
    graph_rag_controller_max_hops: int = Field(3, ge=1, le=3)
    graph_rag_sleeve_max_steps: int = Field(5, ge=1, le=10)
    # 慢查询观测阈值（毫秒）
    graph_rag_slow_query_ms: int = Field(2000, ge=100, le=60000)
    # 只读查询瞬时失败重试次数（写路径恒不重试，防重复写入）
    graph_rag_read_retry: int = Field(1, ge=0, le=3)
    # DDL 后等心跳生效的上限（秒）：CREATE SPACE/TAG 需等 storage 心跳（默认 ~10s）
    graph_rag_heartbeat_timeout_sec: int = Field(30, ge=5, le=120)

    # ============ graph_rag 限流 ============
    rate_limit_graph_per_min: int = 30

    # ============ Logging ============
    log_dir: str = "logs"
    log_max_bytes: int = 104857600  # 100 MB
    log_backup_count: int = 10
    log_level_thread: str = "INFO"

    # ============ 和风天气 QWeather ============
    # 私有化部署 host（用户提供的私有域名）
    qweather_base_url: str = "https://ku3mdb5b4t.re.qweatherapi.com"
    qweather_api_key: Optional[str] = None  # 必填，启动后调 /v1/weather/health 验证
    qweather_request_timeout_sec: float = 8.0   # 实时天气响应快，比 MinerU 短
    qweather_connect_timeout_sec: float = 3.0
    qweather_max_retries: int = 2
    qweather_backoff_initial_sec: float = 0.5
    qweather_default_lang: str = "zh-hans"
    qweather_default_unit: str = "m"  # metric

    # ============ 和风缓存 TTL（秒）============
    # 天气数据变化慢，Redis 缓存避免触 QPS 上限
    qweather_cache_ttl_now_sec: int = 600        # 实时 10min
    qweather_cache_ttl_minutely_sec: int = 300   # 分钟级 5min
    qweather_cache_ttl_hourly_sec: int = 1800    # 小时级 30min
    qweather_cache_ttl_daily_sec: int = 3600     # 每日 1h
    qweather_cache_ttl_alerts_sec: int = 300     # 预警 5min（高时效短 TTL）

    # ============ 和风限流 ============
    rate_limit_qweather_per_min: int = 30

    # ============ Chat History TTL（月度过期自动删除）============
    # 消息过期阈值（月；0=禁用 TTL）。默认 6 个月。
    # 单位用「月」是运维直觉；底层换算 30.44 天/月（年均分）。
    # 例：6 → 约 182.6 天后过期
    chat_ttl_months: int = 6
    # TTL GC 后台任务循环间隔（秒）；默认 6h
    chat_ttl_gc_interval_sec: int = 6 * 3600
    # 单轮 GC 单租户删除消息上限（防一次锁太多行 / 文件 IO 雪崩）
    chat_ttl_gc_batch_size: int = 1000
    # 单轮 GC 单租户处理资产上限（防一次性查太多缩略图）
    chat_ttl_gc_asset_batch_size: int = 500
    # session 消息全删后是否连同 session 行 + 文件目录一起删
    # False（默认）：保留 session 元数据（用户后续可重建对话）
    # True：消息清空即删整个 session（存储更省，但 sidebar 历史消失）
    chat_ttl_delete_empty_session: bool = False

    # ============ 用户偏好学习（app/agent/user_preferences/ + middleware）============
    # 总开关：关闭后注入/总结/裁剪全部跳过（即时回滚）
    user_prefs_enabled: bool = True
    # 偏好档案根目录：{root}/enterprise-{eid}/user-{uid}/preferences.md
    user_prefs_root: str = "./app/data/user_preferences"
    # 触发阈值：满 N 条用户消息（HumanMessage）触发后台总结，使用点 clamp [3, 100]
    user_prefs_summarize_threshold: int = 10
    # 单次喂给总结 LLM 的增量消息上限，使用点 clamp [10, 200]
    user_prefs_window_max: int = 40
    # 偏好 md 读缓存 TTL（秒；总结落盘后主动失效，TTL 是兜底）
    user_prefs_cache_ttl_sec: float = 60.0
    # 后台总结 LLM 超时（秒）
    user_prefs_llm_timeout_sec: float = 60.0
    # 后台总结全局并发上限（防多用户同时触发总结风暴挤占 provider 配额，
    # 影响其他用户主 agent 延迟；只在 bg task 内等待，主路径无感）
    user_prefs_max_concurrent_summaries: int = 2
    # 总结触发后 checkpoint 裁剪保留条数，使用点 clamp [4, 500]
    user_prefs_keep_recent_messages: int = 2
    # 偏好档案长度上限（字符）：手动编辑（PUT 413）与后台总结落盘截断
    # 共用同一上限，使用点 clamp [100, 8000]
    user_prefs_max_chars: int = 1000

    # ============ 用户偏好端点限流 ============
    rate_limit_pref_get_per_min: int = 60
    rate_limit_pref_put_per_min: int = 10

    # ============ 算子服务 operator（独立 FastAPI 项目 :8005）============
    # 四算子：意图识别 / 威胁评估 / 态势综合（真实 LLM）+ 方案生成（规则模板）
    operator_base_url: str = "http://192.168.139.45:8005"
    # operator_base_url: str = "http://192.168.139.47:8000"
    operator_connect_timeout_sec: float = 3.0   # 连不上快速失败（算子挂了单目标降级）
    operator_request_timeout_sec: float = 30.0  # read 放宽：算子内部还要调 LLM
    operator_max_retries: int = 2
    operator_backoff_initial_sec: float = 0.5


    # ============ 指控平台 C2（Command and Control，C2） 接口客户端（app/agent/tool/_shared/c2.py）============
    # 当前指向本服务的指控平台模拟（app/simulation）；真实指控系统对接时只改 base_url
    c2_base_url: str = "http://127.0.0.1:8000"
    # c2_base_url: str = "http://192.168.139.39:10010"
    c2_connect_timeout_sec: float = 3.0   # 连不上快速失败（回环 localhost 近乎即时）
    c2_request_timeout_sec: float = 10.0  # read：模拟端点纯内存写，放宽防偶发抖动

    # ============ 增量航迹接入链（app/agent/tracks/）============
    tracks_channel: str = "tracks:incremental"  # 指控平台增量航迹 Redis 频道
    tracks_window_sec: int = 300                # 时间窗 TTL：过时航迹点自动淘汰
    # 主控自动激活总开关（演示/排障可关：只入队不研判）
    tracks_auto_activation_enabled: bool = True
    # 主控（指控）智能体定时激活周期（秒）：到点且近端有推送才激活主控调度链
    # （内含海防研判 graph；对齐 P2 心跳节奏，智能体 LLM 约 12s 耗时须留余量；
    # 改小前先算成本：默认 2880 轮/天）
    tracks_supervisor_activation_interval_sec: float = 10
    # 近端推送活跃闸（秒）：近 N 秒 subscriber 有收包才跑海防 graph（窗口 300s TTL
    # 太粗，剧本停推后最长 5 分钟仍白跑 LLM；本闸停推即秒级静默）。须 ≤ 定时周期
    tracks_push_fresh_sec: float = 5.0
    # 直连研判循环退避睡眠（秒）：闸门不放行或空窗轮（研判目标为 0）的间歇；
    # 活跃时零等待直连下一轮（节拍 = 上一轮关键路径耗时，无定时周期）
    tracks_direct_loop_idle_sec: float = 1.0
    # 单拍主控激活墙钟（秒）：变体决策 ~1.5s + 工具内研判（图墙钟 180s）+ 收尾
    tracks_supervisor_activation_timeout_sec: float = 240.0
    # 主控记忆滑窗上限：supervisor-timer（每拍激活 3~5 条：节拍 Human + 工具
    # 返回 ToolMessage + 收尾 AI）与 supervisor-consult（研判回写每轮 2 条 +
    # 值班员对话轮）双 thread 共用本上限；无界累积拖慢全量加载；≈8 拍记忆
    tracks_supervisor_memory_max_messages: int = 60
    # 系统 AuthContext 身份（后台自动激活不走 JWT 链；token 用量记到该用户名下）
    tracks_system_tenant_id: int = 1
    tracks_system_user_id: int = 1

    # ============ 全链路 Trace（app/trace/，span 持久化 MySQL）============
    trace_enabled: bool = True                # 总开关（关=埋点零开销直返）
    trace_flush_interval_sec: float = 3.0     # flusher 兜底节拍（秒；span 到达事件唤醒即时 flush，本值为防事件丢失的兜底周期）
    trace_flush_debounce_sec: float = 0.2     # span 到达唤醒后的去抖合并窗（秒；实时性 vs INSERT 批数平衡——透视屏逐任务点亮可见延迟 ≈ 此值+缓存+轮询）
    trace_retention_days: int = 3             # span 保留天数（0=禁用 GC）；日增 3-5 万行
    trace_gc_interval_sec: float = 600.0      # GC 检查周期（秒，内嵌 flusher）
    trace_span_json_max_bytes: int = 1048576  # 单 span payload 上限（1MB，超限逐级降载；tracks_window 全量快照 2 目标≈200KB，10 目标内不触发降载）

    # ============ 指控平台仿真数据源（app/simulation/knowledge.py）============
    # 想定/知识库真相源的文件覆盖：非空则启动期加载 .json/.yml/.yaml，
    # pydantic 校验失败拒绝启动（fail-fast）；空则用内置常量 DEFAULT_*
    simulation_scenario_file: str = ""
    simulation_knowledge_file: str = ""
    # 仿真剧本未知目标总数（含剧本 T-17/T-21；超出部分确定性生成 T-Uxx）。
    # 1~197（= 200 契约批上限 - 3 友方，满配总目标恰 200 不超批）；
    # 0 会让全窗只剩友方 → 研判链恒无数据不推卡，压测无意义。
    # 非法值启动期 fail-fast。
    simulation_unknown_target_count: int = Field(default=2, ge=1, le=197)

    # ============ 海防研判子图（app/agent/subagent/maritime/）============
    # 整图墙钟（N 目标 × 2 算子 + 海防智能体 LLM + 主控回写的最坏路径）
    maritime_graph_timeout_sec: float = 180.0
    maritime_operator_concurrency: int = 1000      # Send 并行算子限流（防打爆 operator）
    # ---- 海防智能体（图内 analyze_node 节点，LLM agent + 独立 checkpoint）----
    maritime_agent_timeout_sec: float = 45.0         # 智能体单轮墙钟（超时降级模板）
    maritime_agent_consult_timeout_sec: float = 60.0  # consult 对话墙钟（值班员在等）
    maritime_agent_memory_max_messages: int = 40      # thread 记忆滑窗上限（超限成对删最老轮对）

    # ============ 方案生成智能体（app/agent/subagent/coa_agent/）============
    # 墙钟须 ≥ LLM 单请求超时（token_plan.py timeout=120）：墙钟包两轮 LLM
    # （20k+ prompt / 结构化长 JSON 输出 2~3k tokens）+ 工具 + checkpoint
    coa_agent_timeout_sec: float = 300.0        # 单次方案生成墙钟（双入口均异步体验）
    # ≈6 个完整轮（无工具每轮恰 Human+AI 2 条；Human 八段材料含知识图谱/
    # 想定/航迹全量 ~8-15k tokens，窗口再大会顶爆时间预算；6 轮足以支撑
    # 处置沿革连贯性参考）
    coa_agent_memory_max_messages: int = 12     # thread 记忆滑窗上限（按完整轮删）
    # 快速路径（suggestions 空）planText LLM 总结限时：材料紧凑输出短 JSON，
    # 远小于完整链墙钟；超时回退模板渲染保底（方案必达）
    coa_plan_text_timeout_sec: float = 20.0

    # ============ 文书与报告生成智能体（app/agent/subagent/report_agent/）============
    # 一次性任务（无 checkpointer/无工具）：单条 HumanMessage（执行日志 JSON +
    # 处置方案 md）→ 单轮 LLM 产出简报 md；后台异步（指挥端不实时等待）
    report_agent_timeout_sec: float = 120.0    # 单次简报生成墙钟

    @model_validator(mode="after")
    def _validate_prod_secrets(self) -> "Settings":
        """prod 环境强制校验 JWT secret 不是默认值，防忘改。"""
        if self.env == "prod" and self.jwt_secret == "change-me-in-prod":
            raise ValueError(
                "JWT_SECRET must be set to a strong value in production "
                "(current is the default placeholder)"
            )
        return self


settings = Settings()

# 第三方库（LangSmith/Tavily/langchain-openai/langchain-deepseek）内部直接读 os.environ；
# BaseSettings 不会把业务字段回写。下面这些 env 仍由顶部 `load_dotenv(".env")` 灌入 os.environ，
# 不进 Settings 实例（避免重复声明）：
#   LANGSMITH_TRACING / LANGSMITH_ENDPOINT / LANGSMITH_API_KEY / LANGSMITH_PROJECT
#   TAVILY_API_KEY
#   OPENAI_API_KEY / DEEPSEEK_API_KEY
