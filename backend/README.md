7.23实现了前后端认证部分，未实现对多agent结构的优化**

Swagger 一键测试流程：
  1. 打开 http://localhost:8000/docs
  2. 找 POST /v1/auth/bootstrap → Try it out → 填 body：
  {
    "username": "alice",
    "email": "alice@x.com",
    "password": "Alice1234",
    "enterprise_name": "Acme Inc",
    "enterprise_slug": "acme"
  }
  2. → Execute → 复制响应里的 access_token
  3. 右上角 Authorize 🔒 → 粘贴 access_token（不带 Bearer  前缀）→ Authorize
  4. 测试 /me、/enterprises/{eid}/members、/enterprises/{eid}/roles 等 13 个带锁端点，自动带 Authorization 头

  Bootstrap 内部在一个事务里串了三步：register → create_enterprise（自动产出 owner/admin/member 角色 + 把创建者设为 owner）→ login_enterprise（签发
  token）。生产环境建议按 ENV 关掉。


步骤2返回
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIiwidGVuYW50X2lkIjoxLCJpYXQiOjE3ODU0ODU3NDMsImV4cCI6MTc4NTUwMzc0MywianRpIjoiNzdlZjhlNmItMjJiYy00YmFiLWFkZWQtNmU5MDgxYWMwMjhkIiwidHlwZSI6ImFjY2VzcyIsInJvbGVzIjpbIm93bmVyIl0sInNjb3BlcyI6WyJhc3Nlc3NtZW50OnJlYWQiLCJhdWRpdDpyZWFkIiwiZGVmZW5zZTphc3Nlc3MiLCJkZWZlbnNlOnJlYWQiLCJkZXZpY2U6cmVhZCIsImVudGVycHJpc2U6Y3JlYXRlIiwiZW50ZXJwcmlzZTpkZWxldGUiLCJlbnRlcnByaXNlOnJlYWQiLCJlbnRlcnByaXNlOnVwZGF0ZSIsImludml0YXRpb246Y3JlYXRlIiwiaW52aXRhdGlvbjpkZWxldGUiLCJpbnZpdGF0aW9uOnJlYWQiLCJtZW1iZXI6aW52aXRlIiwibWVtYmVyOnJlYWQiLCJtZW1iZXI6cmVtb3ZlIiwibWVtYmVyOnVwZGF0ZSIsInBlcm1pc3Npb246cmVhZCIsInJvbGU6Y3JlYXRlIiwicm9sZTpkZWxldGUiLCJyb2xlOnJlYWQiLCJyb2xlOnVwZGF0ZSIsInRhcmdldDpyZWFkIiwidXNlcjpjcmVhdGUiLCJ1c2VyOmRlbGV0ZSIsInVzZXI6cmVhZCIsInVzZXI6dXBkYXRlIiwiem9uZTpyZWFkIl19.IkkxTil3IkA5UCAsD1-dVyiSqSEaFKAjUHSsH_cZ38U",
  "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIiwidGVuYW50X2lkIjoxLCJpYXQiOjE3ODU0ODU3NDMsImV4cCI6MTc4NjA5MDU0MywianRpIjoiMGYzODE1YjYtOTlkYi00Zjk4LThhNGQtMzdhNGY1NTg3ZTAxIiwidHlwZSI6InJlZnJlc2gifQ.XnFSxoojOZSBinJ8OsAb4aZ0ziEXboZa4p7GZubvqR8",
  "token_type": "Bearer",
  "expires_in": 18000,
  "scopes": [
    "assessment:read",
    "audit:read",
    "defense:assess",
    "defense:read",
    "device:read",
    "enterprise:create",
    "enterprise:delete",
    "enterprise:read",
    "enterprise:update",
    "invitation:create",
    "invitation:delete",
    "invitation:read",
    "member:invite",
    "member:read",
    "member:remove",
    "member:update",
    "permission:read",
    "role:create",
    "role:delete",
    "role:read",
    "role:update",
    "target:read",
    "user:create",
    "user:delete",
    "user:read",
    "user:update",
    "zone:read"
  ],
  "roles": [
    "owner"
  ]
}


聊天历史 v2 接口使用指南

  所有接口需 Authorization: Bearer <access_token>，自动按 JWT 中的 tenant_id / user_id 隔离。

  1. 会话列表（搜索 + 过滤 + 分页）

  GET /v1/chat/sessions?keyword=&pinned_only=false&include_archived=false&page=1&page_size=20

  ┌──────────────────┬────────┬────────────────────────────────────────────────────────────────────────────┐
  │       参数       │  类型  │                                    说明                                    │
  ├──────────────────┼────────┼────────────────────────────────────────────────────────────────────────────┤
  │ keyword          │ string │ 命中 title / last_user_msg_snippet / last_assistant_msg_snippet / keywords │
  ├──────────────────┼────────┼────────────────────────────────────────────────────────────────────────────┤
  │ pinned_only      │ bool   │ 仅置顶                                                                     │
  ├──────────────────┼────────┼────────────────────────────────────────────────────────────────────────────┤
  │ include_archived │ bool   │ 含归档                                                                     │
  ├──────────────────┼────────┼────────────────────────────────────────────────────────────────────────────┤
  │ page / page_size │ int    │ 分页（page_size ≤ 100）                                                    │
  └──────────────────┴────────┴────────────────────────────────────────────────────────────────────────────┘

  返回 SessionListPage{total, page, page_size, items[SessionDetail]}，排序 pinned DESC, last_message_at DESC。

  2. 单会话元数据

  GET /v1/chat/sessions/{thread_id}

  跨租户/不存在 → 404。

  3. 更新会话（PATCH）

  PATCH /v1/chat/sessions/{thread_id}
  Content-Type: application/json

  {"title": "新标题", "tags": ["海域","态势"], "pinned": true, "archived": false}

  至少 1 个字段非 None，否则 422。title 非空时自动置 title_edited=True。

  4. 删除会话

  DELETE /v1/chat/sessions/{thread_id}

  幂等：再删返 deleted=false, message_count=0。同时清 3 表（chat_messages / chat_message_keywords / chat_sessions）+ 文件目录。

  5. 单会话消息列表

  GET /v1/chat/sessions/{thread_id}/messages?page=1&page_size=50

  按 created_at ASC 排序，跨租户返空。

  6. 单会话导出

  POST /v1/chat/sessions/{thread_id}/export
  Content-Type: application/json

  {"format": "md"}    # 或 "json"

  返回 Content-Disposition: attachment; filename="chat-{thread_id}.md"。

  7. 批量导出（zip）

  GET /v1/chat/sessions/export

  返回 zip（含 manifest.json + 每会话 .md）。超 100 个会话截断，加 X-Truncated: true 头。无会话 → 404。

  8. 跨会话全文搜索

  POST /v1/chat/messages/search
  Content-Type: application/json

  {"keyword": "黄岩岛", "thread_id": null, "page": 1, "page_size": 50}

  返回 SearchResultPage{total, items[{thread_id, thread_title, message_id, role, content_snippet, created_at}]}，snippet 含 <mark>关键词</mark> 高亮。

  数据自动写入路径

  无需手动写入。每次 /v1/chat/completions 完成后，stream_chat / nonstream_chat 自动调用 apersist_messages：

  - ✅ MySQL chat_messages（含 message_uuid 幂等）
  - ✅ MySQL chat_message_keywords（jieba 切词倒排）
  - ✅ 文件 chat_history/enterprise-{eid}/user-{uid}/{thread_id}/messages.jsonl
  - ✅ 文件 .../manifest.json（会话元数据）

  异常永不阻塞主聊天；文件 IO 连续失败 5 次熔断 60s。

  前端调用示例（axios）

  // 列表
  const { data } = await api.get('/v1/chat/sessions', { params: { keyword: '海域' } })

  // 搜索
  const { data } = await api.post('/v1/chat/messages/search', { keyword: '黄岩岛' })

  // 改标题
  await api.patch(`/v1/chat/sessions/${threadId}`, { title: '新标题' })

  // 下载 zip
  const res = await api.get('/v1/chat/sessions/export', { responseType: 'blob' })
  saveAs(res.data, 'chat-history.zip')

  数据初始化（prod 部署必跑一次）

  # dry-run 看会执行什么
  uv run python -m app.agent.defense.migrations.add_chat_messages_and_keywords

  # 真正执行
  uv run python -m app.agent.defense.migrations.add_chat_messages_and_keywords --apply

  dev 模式 Base.metadata.create_all 自动建表，无需手动迁移。

  限流（每 IP/分钟）

  ┌────────────────────────────┬────────┐
  │            接口            │  限流  │
  ├────────────────────────────┼────────┤
  │ list / get / list_messages │ 30/min │
  ├────────────────────────────┼────────┤
  │ PATCH / DELETE / export 单 │ 10/min │
  ├────────────────────────────┼────────┤
  │ search                     │ 30/min │
  ├────────────────────────────┼────────┤
  │ export 批量 zip            │ 1/min  │
  └────────────────────────────┴────────┘