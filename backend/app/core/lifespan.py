"""应用 lifespan：启动时构建 agent 单例（含 MCP 工具），停止时关闭 MCP 子进程。"""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from app.core.config import settings

logger = logging.getLogger(__name__)


async def _notif_gc_loop() -> None:
    """消息系统双阶段 GC 后台任务。

    每 settings.notif_gc_interval_sec（默认 5 分钟）扫一次：
    - 每 1 个周期（5min）：archive read + 7d + 非 critical → archived
    - 每 6 个周期（30min）：purge archived + 30d → DELETE

    永不抛异常（每阶段独立 try/except），任务级 CancelledError 让 lifespan 处理。
    """
    # 启动后等 60s 避开服务启动期 IO 高峰
    try:
        await asyncio.sleep(60)
    except asyncio.CancelledError:
        return

    tick = 0
    while True:
        tick += 1
        try:
            from app.notifications import service as notif_svc
            # 每周期都跑 archive（5min 一次）
            archived = await notif_svc.agc_archive()
            if archived:
                logger.info("notif gc: archived %d rows", archived)
            # 每 6 个周期跑 purge（约 30min）
            if tick % 6 == 0:
                purged = await notif_svc.agc_purge()
                if purged:
                    logger.info("notif gc: purged %d rows", purged)
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.warning("notif gc loop error: %s", e)

        try:
            await asyncio.sleep(settings.notif_gc_interval_sec)
        except asyncio.CancelledError:
            return


async def _mineru_orphan_gc_loop() -> None:
    """MinerU 文档一致性 GC 后台任务。

    每 settings.mineru_doc_gc_interval_sec（默认 6h）扫一次：
    MySQL mineru_documents 为真相源，删 FS raw_files 与 Milvus 双集合中的孤儿；
    三重保护（在途任务 / meta_pending / FS mtime 宽限）防误删在途入库数据。
    interval<=0 整体禁用。永不抛异常（业务异常已在 service 内部消化），
    任务级 CancelledError 让 lifespan 处理。
    """
    # 启动后等 120s：等 meta_reconcile 对账完成再判定孤儿，避开启动期窗口
    try:
        await asyncio.sleep(120)
    except asyncio.CancelledError:
        return

    if settings.mineru_doc_gc_interval_sec <= 0:
        logger.info("mineru doc gc loop disabled (interval<=0)")
        return

    while True:
        try:
            from app.agent.rag.mineru_rag.service import agc_orphan_documents
            stats = await agc_orphan_documents()
            if stats.get("milvus_deleted_pairs") or stats.get("fs_deleted_dirs"):
                logger.info("mineru doc gc: %s", stats)
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.warning("mineru doc gc loop error: %s", e)

        try:
            await asyncio.sleep(settings.mineru_doc_gc_interval_sec)
        except asyncio.CancelledError:
            return


async def _chat_asset_gc_loop() -> None:
    """聊天资产孤儿 GC 后台任务（Phase 8）。
    每 chat_asset_gc_interval_sec（默认 1h）扫一次：
    - 删 message_uuid IS NULL AND created_at < NOW() - threshold 的资产
    - 多 enterprise 隔离：先 SELECT DISTINCT enterprise_id，逐个跑

    永不抛异常（每个 enterprise 独立 try/except），任务级 CancelledError 让 lifespan 处理。
    """
    # 启动后等 60s 再首次跑，避开服务启动期 IO 高峰
    try:
        await asyncio.sleep(60)
    except asyncio.CancelledError:
        return

    while True:
        try:
            from sqlalchemy import select
            from app.chat.history.models import ChatAsset
            from app.chat.history import assets_service
            from app.chat.history import metrics as asset_metrics
            from app.db.mysql.session import async_session_factory

            async with async_session_factory() as s:
                stmt = select(ChatAsset.enterprise_id).distinct()
                eids = [r[0] for r in (await s.execute(stmt)).all()]

            total_deleted = 0
            for eid in eids:
                # 单 enterprise 失败不影响其他
                try:
                    n = await assets_service.adelete_orphan_assets(enterprise_id=eid)
                    total_deleted += n
                except Exception as e:
                    logger.warning(
                        "asset gc enterprise=%d failed: %s", eid, e,
                    )
            if total_deleted:
                logger.info(
                    "asset gc: cleaned %d orphans across %d enterprises",
                    total_deleted, len(eids),
                )
            try:
                asset_metrics.set_orphan_count(total_deleted)
            except Exception:
                pass
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.warning("asset gc loop error: %s", e)

        # 等下一轮（CancelledError 优先）
        try:
            await asyncio.sleep(settings.chat_asset_gc_interval_sec)
        except asyncio.CancelledError:
            return


async def _persist_retry_loop() -> None:
    """聊天持久化重试消费者（Phase 1.6 尾巴）。

    _deferred_persist 失败时入 Redis list `chat_persist:retry:<thread_id>`，
    本 loop 每 60s 扫一次该前缀的所有 key，逐条重试。

    重试内容：仅写 MySQL（apersist_messages），不重试 agent.aget_state
    （checkpoint 可能已过期；失败仅丢失消息持久化，主聊天路径无感）。

    永不抛异常（单条失败入二次队列或丢弃），任务级 CancelledError 让 lifespan 处理。
    """
    try:
        await asyncio.sleep(120)  # 启动后等 2 分钟，避开启动期
    except asyncio.CancelledError:
        return

    while True:
        try:
            import json as _json
            from app.db.redis.clients import str_redis_client as _rds
            from app.chat.history.service import apersist_messages
            from app.chat.history import _upsert_session_index
            from langchain_core.messages import HumanMessage, AIMessage

            # SCAN 所有 retry key（不用 KEYS 防阻塞）
            keys = []
            async for k in _rds.scan_iter(match="chat_persist:retry:*", count=100):
                keys.append(k)

            total_retried = 0
            total_failed = 0
            for key in keys:
                # 取出该 thread 所有 pending payload（最多 50 条）
                payloads = await _rds.lrange(key, 0, -1)
                if not payloads:
                    continue
                thread_id = key.split(":", 2)[-1]

                # 重试每一条；成功跳过，失败再入队（计数防无限循环）
                still_failed: list[str] = []
                for raw in payloads:
                    try:
                        data = _json.loads(raw)
                        eid = int(data["enterprise_id"])
                        uid = int(data["user_id"])
                        user_text = data.get("user_text", "")
                        assistant_text = data.get("assistant_text", "")
                        attempts = int(data.get("attempts", 0)) + 1

                        # 5 次仍失败 → 放弃（防 Redis 队列无限增长）
                        if attempts >= 5:
                            total_failed += 1
                            logger.warning(
                                "persist retry give up tid=%s attempts=%d",
                                thread_id, attempts,
                            )
                            continue

                        # 仅重建 messages（无 agent_state 时只能用 user_text/assistant_text）
                        messages = [
                            HumanMessage(content=user_text),
                            AIMessage(content=assistant_text),
                        ]
                        try:
                            await _upsert_session_index(
                                thread_id=thread_id,
                                enterprise_id=eid,
                                user_id=uid,
                                user_msg=user_text,
                                assistant_msg=assistant_text,
                            )
                            await apersist_messages(
                                enterprise_id=eid, user_id=uid,
                                thread_id=thread_id, messages=messages,
                            )
                            total_retried += 1
                        except Exception as e:
                            # 单条失败：attempts++ 再入队
                            data["attempts"] = attempts
                            data["last_error"] = str(e)[:200]
                            still_failed.append(_json.dumps(data, ensure_ascii=False))
                    except Exception as e:
                        logger.warning("persist retry parse failed: %s", e)

                # 重写 still_failed 回 key（覆盖式：先 del 再 rpush）
                await _rds.delete(key)
                if still_failed:
                    await _rds.rpush(key, *still_failed)
                    await _rds.expire(key, 24 * 3600)

            if total_retried or total_failed:
                logger.info(
                    "persist retry: %d recovered, %d abandoned",
                    total_retried, total_failed,
                )
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.warning("persist retry loop error: %s", e)

        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            return


async def _chat_ttl_gc_loop() -> None:
    """聊天历史 TTL 后台任务（月度过期自动删除）。

    每 chat_ttl_gc_interval_sec（默认 6h）扫一次：
    - 全租户 SELECT DISTINCT enterprise_id FROM chat_messages
    - 逐 enterprise 调 adelete_expired_messages
    - chat_ttl_months=0 时整体跳过

    永不抛异常（单租户失败仅 WARN），任务级 CancelledError 让 lifespan 处理。
    """
    # 启动后等 120s（避开启动期 IO 高峰）
    try:
        await asyncio.sleep(120)
    except asyncio.CancelledError:
        return

    while True:
        try:
            from sqlalchemy import select
            from app.chat.history.models import ChatMessage
            from app.chat.history.service import adelete_expired_messages
            from app.chat.history import metrics as _m
            from app.db.mysql.session import async_session_factory

            _m.inc_ttl_gc_run()

            # 0 值整体跳过（与单租户内部判断双保险）
            if settings.chat_ttl_months <= 0:
                logger.debug(
                    "ttl gc skipped (chat_ttl_months=0)",
                )
            else:
                async with async_session_factory() as s:
                    stmt = select(ChatMessage.enterprise_id).distinct()
                    eids = [r[0] for r in (await s.execute(stmt)).all()]

                total_msgs = 0
                total_assets = 0
                for eid in eids:
                    try:
                        result = await adelete_expired_messages(enterprise_id=eid)
                        total_msgs += result["messages"]
                        total_assets += result["assets_deleted"]
                    except Exception as e:
                        logger.warning(
                            "ttl gc enterprise=%d failed: %s", eid, e,
                        )
                        try:
                            _m.inc_ttl_gc_error()
                        except Exception:
                            pass

                if total_msgs or total_assets:
                    logger.info(
                        "ttl gc: cleaned %d msgs + %d assets across %d enterprises",
                        total_msgs, total_assets, len(eids),
                    )
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.warning("ttl gc loop error: %s", e)

        # 等下一轮（CancelledError 优先）
        try:
            await asyncio.sleep(settings.chat_ttl_gc_interval_sec)
        except asyncio.CancelledError:
            return


async def _mineru_meta_reconcile() -> None:
    """启动期消费 mineru:meta_pending 队列。

    每条 entry 含 _apersist_document_meta 的完整 payload，replay 时直接调
    repo_mysql.aupsert_document；单条失败仅 WARN 不阻塞，剩余条目留待下次启动。
    """
    try:
        from app.agent.rag.mineru_rag import task_store
        from app.agent.rag.mineru_rag import repository_mysql as repo_mysql
    except Exception as e:
        logger.warning("mineru meta reconcile skipped (import failed): %s", e)
        return

    pending = await task_store.pop_meta_pending_batch(1000)
    if not pending:
        return
    logger.info("mineru meta reconcile: %d pending entries", len(pending))
    recovered = 0
    for entry in pending:
        payload = entry.get("payload") or {}
        try:
            await repo_mysql.aupsert_document(**payload)
            recovered += 1
        except Exception as e:
            # 重新入队，下次启动再试；不阻塞其他条目
            logger.warning(
                "mineru meta reconcile entry failed (re-queue): eid=%s did=%s err=%s",
                entry.get("eid"), entry.get("did"), e,
            )
            try:
                await task_store.mark_meta_pending(
                    enterprise_id=int(entry.get("eid", 0)),
                    document_id=int(entry.get("did", 0)),
                    payload=payload,
                )
            except Exception:
                logger.warning("mineru meta re-queue failed; entry lost")
    logger.info("mineru meta reconcile: %d/%d recovered", recovered, len(pending))


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动 MCP server 子进程 → 加载 tools → 构建带 tools 的 agent。

    MCP 子进程必须在 agent 整个生命周期内存活，所以 tools_context() 包住 yield；
    退出时由 __aexit__ 自动 kill 子进程。

    降级：
    - MCP 启动失败 → 退化为无 mcp tools 的 agent（仍可启动）
    - agent 构建失败 → app.state.agent = None，接口返回 503
    - Redis 异常：set_agent 内部 try/except，返回 checkpointer=None 的无状态 agent
    """
    from app.agent.main import set_agent

    # ============ RBAC DB 引擎初始化 ============
    # dev 模式自动建表；prod 用 alembic upgrade head
    try:
        from app.core.config import settings
        from app.db.mysql.base import Base
        from app.db.mysql.session import engine, verify_mysql_timezone
        from app.auth import models  # noqa: F401  确保表元数据被注册到 Base.metadata
        from app.chat import models as chat_models  # noqa: F401  会话索引表（P1 新增）
        from app.agent.rag.mineru_rag import models as mineru_rag_models  # noqa: F401  v2 多租户 + 分类管理
        from app.notifications import models as notif_models  # noqa: F401  消息系统通知表
        from app.agent.llm.token_usage import models as token_usage_models  # noqa: F401  token 用量表
        from app.situation import models as situation_models  # noqa: F401  态势卡片存储表（P0 方案链路）
        from app.trace import models as trace_models  # noqa: F401  全链路 span 持久化表（L1/W7）

        # 启动期校验 MySQL 时区设置（dev 警告 / prod 拒绝启动）
        try:
            await verify_mysql_timezone()
        except Exception as e:
            logger.exception("mysql timezone verification failed: %s", e)
            if settings.env == "prod":
                raise  # prod 拒绝启动

        # if settings.env == "dev":
        #     async with engine.begin() as conn:
        #         await conn.run_sync(Base.metadata.create_all)
        logger.info("rbac db engine ready (env=%s)", settings.env)
    except Exception:
        logger.exception("rbac db init failed; auth endpoints will 500 on demand")

    # ============ chat history 子包预热 ============
    # jieba 词典预加载（防首次请求 ~1s 延迟）；失败 lazy init 不阻塞启动
    try:
        from app.chat.history.tokenizer import warmup as jieba_warmup
        jieba_warmup()
    except Exception as e:
        logger.warning("jieba warmup failed (will lazy init): %s", e)

    # chat_history_root 可写探测；失败仅 WARN，运行期熔断器兜底
    try:
        from pathlib import Path
        from app.core.config import settings
        if settings.chat_history_file_enabled:
            root = Path(settings.chat_history_root)
            root.mkdir(parents=True, exist_ok=True)
            if not os.access(root, os.W_OK):
                logger.warning(
                    "chat_history_root not writable: %s (file persistence disabled)",
                    root,
                )
            else:
                logger.info("chat_history_root ready: %s", root)
    except Exception as e:
        logger.warning("chat_history_root init failed: %s", e)

    # user_prefs_root 可写探测；失败仅 WARN（偏好学习自动降级为无偏好）
    if settings.user_prefs_enabled:
        try:
            from pathlib import Path
            prefs_root = Path(settings.user_prefs_root)
            prefs_root.mkdir(parents=True, exist_ok=True)
            if not os.access(prefs_root, os.W_OK):
                logger.warning(
                    "user_prefs_root not writable: %s (preference learning disabled)",
                    prefs_root,
                )
            else:
                logger.info("user_prefs_root ready: %s", prefs_root)
        except Exception as e:
            logger.warning("user_prefs_root init failed: %s", e)

    logger.info("building agent singleton at startup...")

    try:
        from app.agent.rag.document_rag.tools import (
            rag_decomposed_search,
            rag_fulltext_search,
            rag_simple_search,
        )
        rag_tools = [rag_simple_search, rag_decomposed_search, rag_fulltext_search]
    except Exception:
        logger.exception("rag tools import failed; agent will start without them")
        rag_tools = []

    rag_count = len(rag_tools)

    try:
        from app.agent.rag.mineru_rag.tools import (
            mineru_decomposed_search,
            mineru_fulltext_search,
            mineru_simple_search,
        )
        mineru_tools = [
            mineru_simple_search,
            mineru_decomposed_search,
            mineru_fulltext_search,
        ]
    except Exception:
        logger.exception("mineru tools import failed; agent will start without them")
        mineru_tools = []

    mineru_count = len(mineru_tools)

    # ============ 公共工具层（time + weather）============
    # v3 defense 下线后公共工具收敛为 time + weather；
    # supervisor 模式 weather 下沉 inner agent，flat 模式主 agent 直接挂载
    try:
        from app.agent.tool import ALL_COMMON_TOOLS
        common_tools = list(ALL_COMMON_TOOLS)
    except Exception:
        logger.exception("common tools import failed; agent will start without them")
        common_tools = []

    common_count = len(common_tools)

    # ============ 前端 UI 控制工具（需求二十三，main agent 专用）============
    # [临时裁剪] ui_* 工具暂下线（仅注释不删除；恢复 = 还原下方 try 块并删除空列表）。
    # 变量级清空：supervisor/flat/MCP 降级三分支的引用点全部自动生效，拼装行零改动
    # try:
    #     from app.agent.tool import FRONTEND_TOOLS
    #     frontend_tools = list(FRONTEND_TOOLS)
    # except Exception:
    #     logger.exception("frontend ui tools import failed; agent will start without them")
    #     frontend_tools = []
    frontend_tools: list = []

    # ============ 子代理入口工具（route_to_*）============
    # v2.1 supervisor 模式核心：主 agent 仅通过这些工具委派专家
    # v3 defense 下线后：rag_search / weather + 海防研判子图入口
    try:
        from app.agent.subagent.rag_search.tools import (
            route_to_rag_search,
        )
        subagent_tools = [route_to_rag_search]
        # weather 子代理（supervisor 模式专用；flat 模式 weather 工具已在 common_tools）
        # [临时裁剪] route_to_weather 暂下线（连 if 行一起注释——体内只剩
        # 注释会成空块 SyntaxError；恢复 = 还原下方三行）
        # if settings.agent_routing_mode == "supervisor":
        #     from app.agent.subagent.weather.tools import route_to_weather
        #     subagent_tools.append(route_to_weather)
    except Exception:
        logger.exception(
            "subagent tools import failed; agent will start without them"
        )
        subagent_tools = []

    # 海防咨询工具（独立 try：挂了不拖垮 rag/weather 子代理）
    # [临时裁剪] route_to_maritime_consult 暂下线（仅注释不删除；恢复 = 还原下方块）
    # try:
    #     from app.agent.subagent.maritime.tools import route_to_maritime_consult
    #     subagent_tools.extend([route_to_maritime_consult])
    # except Exception:
    #     logger.exception(
    #         "maritime tools import failed; agent will start without them"
    #     )

    # 处置方案生成工具（独立 try：凭态势 id 调方案智能体，挂了不拖垮前三者）
    try:
        from app.agent.subagent.coa_agent.tools import route_to_coa
        subagent_tools.extend([route_to_coa])
    except Exception:
        logger.exception(
            "coa_agent tools import failed; agent will start without it"
        )

    # 手工单目标研判工具（独立 try：op_intent/op_threat 算子 HTTP 工具，
    # 按名单 import；旧 op_situation_synthesis 已删除，综合研判走下方
    # route_to_situation_agent）
    operator_tools: list = []
    try:
        from app.agent.tool.operators import op_intent, op_threat
        operator_tools = [op_intent, op_threat]
    except Exception:
        logger.exception(
            "operator tools import failed; agent will start without them"
        )

    # 态势智能体路由工具（独立 try：situation_agent 包「算子+LLM」综合研判）
    situation_tools: list = []
    try:
        from app.agent.subagent.situation_agent.tools import (
            route_to_situation_agent,
        )
        situation_tools = [route_to_situation_agent]
    except Exception:
        logger.exception(
            "situation agent tool import failed; agent will start without it"
        )


    subagent_count = len(subagent_tools)

    try:
        # [临时裁剪] MCP server 子进程启动关闭（仅注释不删除；恢复 = 还原
        # 下方 import 行并删除 noop 顶替）。noop 空上下文管理器同名遮蔽：
        # async with 行与体内 200+ 行缩进零改动，mcp_tools 恒为 []，
        # supervisor/flat/日志 len() 引用全部安全，except 降级分支永不触发
        # from app.agent.mcp.client import tools_context

        @asynccontextmanager
        async def tools_context():
            yield []

        async with tools_context() as mcp_tools:
            # v2.1 按路由模式装配主 agent 工具
            if settings.agent_routing_mode == "supervisor":
                # supervisor 模式（当前裁剪态）：time + route_to_rag_search/
                # route_to_coa/route_to_situation_agent + op_intent/op_threat
                # （ui_*/weather/maritime_consult/MCP 临时裁剪）
                from app.agent.tool.time import get_current_time
                main_tools = (
                    [get_current_time]
                    + frontend_tools
                    + list(subagent_tools)
                    + list(mcp_tools)
                    + list(operator_tools)
                    + list(situation_tools)
                )
                # supervisor 模式不挂 rag/mineru/common（下沉到 inner agent）
                logger.info(
                    "agent mode=supervisor, main_tools=%d (time+routes+operators"
                    "+situation+mcp=%d, submerged rag=%d mineru=%d common=%d)",
                    len(main_tools), len(mcp_tools),
                    rag_count, mineru_count, common_count,
                )
                all_tools = main_tools
            else:
                # flat 模式（旧，回退用）：全部工具挂主 agent
                all_tools = (
                    list(mcp_tools)
                    + rag_tools
                    + mineru_tools
                    + common_tools
                    + subagent_tools
                    + frontend_tools
                    + operator_tools
                    + situation_tools
                )
                logger.info(
                    "agent mode=flat, tools=%d (mcp=%d, rag=%d, mineru=%d, common=%d, subagent=%d)",
                    len(all_tools),
                    len(mcp_tools),
                    rag_count,
                    mineru_count,
                    common_count,
                    subagent_count,
                )
            try:
                app.state.agent = await set_agent(mcp_tools=all_tools)
                # 主 graph 本尊登记（照抄 set_scheduled_agent 注入范式）：
                # 后台研判链回写 supervisor-consult thread 用（app.state 无全局 getter）
                from app.agent.main import set_main_agent
                set_main_agent(app.state.agent)
                logger.info(
                    "agent singleton ready (mode=%s, tools=%d)",
                    settings.agent_routing_mode, len(all_tools),
                )
            except Exception:
                logger.exception("failed to build agent at startup")
                app.state.agent = None

            # 主控调度变体（定时激活）：no-thinking + 共享 checkpointer +
            # 仅挂研判轮工具（用户裁定）——用户实例全工具集不动，结构性隔离；
            # 构建失败注入 None（激活跳拍，不做直调兜底——防双路径）
            scheduled_agent = None
            try:
                from app.agent.main import build_scheduled_agent
                scheduled_agent = await build_scheduled_agent()
                logger.info(
                    "scheduled supervisor agent ready (no-thinking, tools=1)"
                )
            except Exception:
                logger.exception(
                    "scheduled agent build failed; timer activation degraded"
                )
            from app.agent.tracks.activator import set_scheduled_agent
            set_scheduled_agent(scheduled_agent)

            # ============ MinerU RAG 元信息对账（fire-and-forget 补偿）============
            # 上次运行期 fire-and-forget MySQL upsert 失败的任务留在 Redis 队列；
            # 启动时一次性回放（最多 1000 条），单条失败仅 WARN 不阻塞启动。
            # dedup-hit 路径已不写 MySQL，本对账仅覆盖首次上传路径的 transient 失败。
            try:
                await _mineru_meta_reconcile()
            except Exception as e:
                logger.warning("mineru meta reconcile failed (non-fatal): %s", e)

            # 启动 chat asset 孤儿 GC 后台任务（Phase 8）
            gc_task = asyncio.create_task(_chat_asset_gc_loop())
            logger.info("chat asset gc loop started (interval=%ss)",
                        settings.chat_asset_gc_interval_sec)

            # 启动持久化重试消费者（Phase 1.6 尾巴）
            retry_task = asyncio.create_task(_persist_retry_loop())
            logger.info("persist retry loop started (interval=60s)")

            # 启动 TTL GC 后台任务（月度过期自动删除）
            ttl_task = asyncio.create_task(_chat_ttl_gc_loop())
            logger.info(
                "chat ttl gc loop started (interval=%ss, ttl_months=%d)",
                settings.chat_ttl_gc_interval_sec, settings.chat_ttl_months,
            )

            # 启动 notifications 双阶段 GC 后台任务（archive 5min / purge 30min）
            notif_gc_task = asyncio.create_task(_notif_gc_loop())
            logger.info(
                "notif gc loop started (interval=%ss, archive_after=%dd, purge_after=%dd)",
                settings.notif_gc_interval_sec,
                settings.notif_archive_after_days,
                settings.notif_purge_after_days,
            )

            # 启动 MinerU 文档一致性 GC 后台任务（MySQL 真相源，清 FS / Milvus 孤儿）
            mineru_doc_gc_task = asyncio.create_task(_mineru_orphan_gc_loop())
            logger.info(
                "mineru doc gc loop started (interval=%ss, grace_hours=%dh)",
                settings.mineru_doc_gc_interval_sec,
                settings.mineru_doc_gc_grace_hours,
            )

            # 启动 token 用量 flush 后台任务（内存增量 → token_usages 表，内嵌孤儿 GC）
            token_flush_task = None
            if settings.token_usage_enabled:
                from app.agent.llm.token_usage import (
                    shutdown_flush as _token_usage_shutdown_flush,
                    token_usage_flush_loop as _token_usage_flush_loop,
                )
                token_flush_task = asyncio.create_task(_token_usage_flush_loop())
                logger.info(
                    "token usage flush loop started (interval=%ss)",
                    settings.token_usage_flush_interval_sec,
                )

            # 启动增量航迹订阅者（断线重连 + 60s 看门狗；纯入队，研判由直连循环驱动）
            from app.agent.tracks.activator import (
                run_maritime_direct_loop,
                run_supervisor_timer,
            )
            from app.agent.tracks.subscriber import run_tracks_subscriber
            tracks_task = asyncio.create_task(run_tracks_subscriber())
            logger.info(
                "tracks subscriber started (channel=%s)",
                settings.tracks_channel,
            )
            # 定时激活链暂缓（2026-12-23 用户裁定：直连循环替代，压低整轮推送耗时；
            # run_supervisor_timer / 调度变体 / run_maritime_round 工具全部保留，
            # 取消下两行注释并注释 maritime_direct_task 即可切回）：
            # supervisor_timer_task = asyncio.create_task(run_supervisor_timer())
            # logger.info(
            #     "supervisor timer started (interval=%ss, auto_activation=%s)",
            #     settings.tracks_supervisor_activation_interval_sec,
            #     settings.tracks_auto_activation_enabled,
            # )
            # 启动直连研判循环（活跃闸放行时零等待连续轮：单次综合态势算子 +
            # 态势智能体 LLM 构成关键路径，推卡/auto-coa/回写后台化；
            # worker 锁防多副本重复研判语义不变；auto_activation 开关只控制
            # 研判，入队始终进行——值班员手动询问仍可用）
            maritime_direct_task = asyncio.create_task(run_maritime_direct_loop())
            logger.info(
                "maritime direct loop started (idle=%ss, auto_activation=%s)",
                settings.tracks_direct_loop_idle_sec,
                settings.tracks_auto_activation_enabled,
            )

            # 启动 trace span flush 后台任务（内存 buffer → trace_spans 表，内嵌
            # 保留期 GC；埋点热路径零 IO，写库失败整批回 buffer 头重试，不拖垮
            # 研判/方案/简报主链路）
            trace_flush_task = None
            if settings.trace_enabled:
                from app.trace.recorder import (
                    trace_flush_loop as _trace_flush_loop,
                    trace_shutdown_flush as _trace_shutdown_flush,
                )
                trace_flush_task = asyncio.create_task(_trace_flush_loop())
                logger.info(
                    "trace flush loop started (interval=%ss, retention=%dd)",
                    settings.trace_flush_interval_sec, settings.trace_retention_days,
                )

            yield

            # 关闭后台任务（仿真剧本最前：先停剧本推流，防关闭期继续推仿真
            # 航迹触发研判链 LLM；随后 tracks subscriber/timer 同理）
            from app.simulation.publisher import cancel_publisher
            await cancel_publisher()
            tracks_task.cancel()
            # supervisor_timer_task.cancel()  # 定时激活链暂缓（与上方创建行同步注释）
            maritime_direct_task.cancel()
            gc_task.cancel()
            retry_task.cancel()
            ttl_task.cancel()
            notif_gc_task.cancel()
            mineru_doc_gc_task.cancel()
            if token_flush_task is not None:
                token_flush_task.cancel()
            if trace_flush_task is not None:
                trace_flush_task.cancel()
            for t in (tracks_task, maritime_direct_task,
                      gc_task, retry_task, ttl_task, notif_gc_task,
                      mineru_doc_gc_task, token_flush_task, trace_flush_task):
                if t is None:
                    continue
                try:
                    await t
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.warning("background task cancel error", exc_info=True)
            # flush loop 已停（无并发写竞争），关闭期最终 flush 落库
            if settings.token_usage_enabled:
                await _token_usage_shutdown_flush()
            # trace 尾部 span 落库（须在 mysql engine dispose 之前——公共关闭区
            # 在本块之后执行，顺序天然满足）
            if trace_flush_task is not None:
                await _trace_shutdown_flush()
    except Exception:
        logger.exception(
            "mcp setup failed; starting agent without mcp tools"
        )
        try:
            if settings.agent_routing_mode == "supervisor":
                from app.agent.tool.time import get_current_time
                all_tools = (
                    [get_current_time] + frontend_tools + list(subagent_tools)
                    + list(operator_tools) + list(situation_tools)
                )
            else:
                all_tools = (
                    rag_tools + mineru_tools + common_tools + subagent_tools
                    + frontend_tools
                )
            app.state.agent = await set_agent(mcp_tools=all_tools)
            # 主 graph 本尊登记（与 MCP 在线分支同款）：研判回写 supervisor-consult 用
            from app.agent.main import set_main_agent
            set_main_agent(app.state.agent)
            logger.info(
                "agent singleton ready (mode=%s, no mcp tools, tools=%d)",
                settings.agent_routing_mode, len(all_tools),
            )
        except Exception:
            logger.exception("agent build failed")
            app.state.agent = None
        yield

    # 关闭 Redis 连接池
    try:
        # 先终结活跃语音会话（依赖 redis/网络收尾，须在 pool 关闭前）
        from app.agent.voice import voice_shutdown
        await voice_shutdown()
        logger.info("voice sessions closed")
    except Exception:
        logger.exception("voice shutdown failed")

    try:
        from app.db.redis.pool import pool
        await pool.aclose()
        logger.info("redis pool closed")
    except Exception:
        logger.exception("redis pool close failed")

    # 关闭 RBAC DB 引擎
    try:
        from app.db.mysql.session import engine
        await engine.dispose()
        logger.info("rbac db engine disposed")
    except Exception:
        logger.exception("rbac db engine dispose failed")

    # 关闭 MinerU httpx.AsyncClient
    try:
        from app.agent.rag.parser.client import close_mineru_client
        await close_mineru_client()
        logger.info("mineru httpx client closed")
    except Exception:
        logger.exception("mineru httpx client close failed")

    # 关闭 QWeather httpx.AsyncClient
    try:
        from app.agent.tool._shared.weather import close_qweather_client
        await close_qweather_client()
        logger.info("qweather httpx client closed")
    except Exception:
        logger.exception("qweather httpx client close failed")

    # 关闭算子服务 httpx.AsyncClient
    try:
        from app.agent.tool._shared.operators import close_operator_client
        await close_operator_client()
        logger.info("operator httpx client closed")
    except Exception:
        logger.exception("operator httpx client close failed")

    # 关闭指控平台 C2 接口 httpx.AsyncClient
    try:
        from app.c2.client import close_c2_client
        await close_c2_client()
        logger.info("c2 httpx client closed")
    except Exception:
        logger.exception("c2 httpx client close failed")
