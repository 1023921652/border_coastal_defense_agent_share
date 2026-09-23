# context.py
import contextvars
# 定义全局的 Request ID 上下文变量,在同一个请求中共享
request_id_ctx_var = contextvars.ContextVar("request_id", default="")

# RBAC 模块：当前请求的用户与租户上下文（由 auth_middleware / deps 写入）
tenant_id_ctx_var = contextvars.ContextVar("tenant_id", default="")
user_id_ctx_var = contextvars.ContextVar("user_id", default="")

# 当前请求的 scope 列表（tuple，hashable 便于 in 判断）
# 由 with_tenant_context / propagate_tenant_context_from_config 写入；
# repository 与 @tool 内只 get 不 set。
scopes_ctx_var: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "scopes", default=()
)