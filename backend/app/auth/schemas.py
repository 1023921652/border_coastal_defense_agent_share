"""RBAC Pydantic v2 入参/出参 DTO。"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, PlainSerializer, constr, field_validator

from app.core.time import attach_bj_tz


# v3.0 时区统一：API 输出 datetime 必带 +08:00
# naive（DB 列）→ attach 北京时区；aware → astimezone 到北京
BjDatetime = Annotated[
    datetime,
    PlainSerializer(
        lambda v: None if v is None else attach_bj_tz(v).isoformat(),
        return_type=Optional[str],
    ),
]


# ============ 通用 ============
class Ok(BaseModel):
    ok: bool = True


# ============ Auth ============
class UserRegister(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    phone: Optional[str] = Field(default=None, max_length=20)

    @field_validator("password")
    @classmethod
    def _check_pwd(cls, v: str) -> str:
        from app.auth.security import validate_password_strength
        try:
            validate_password_strength(v)
        except ValueError as e:
            raise ValueError(str(e)) from e
        return v


class UserCreated(BaseModel):
    user_id: int
    username: str


class LoginIn(BaseModel):
    """identifier 可以是 username / email / phone。"""
    identifier: str = Field(min_length=1)
    password: str


class EnterpriseBrief(BaseModel):
    id: int
    name: str
    slug: str
    role: Optional[str] = None  # 该用户在此企业的角色名（取首个）


class LoginOut(BaseModel):
    user_id: int
    username: str
    enterprises: list[EnterpriseBrief]


class EnterpriseLoginIn(BaseModel):
    enterprise_id: int
    identifier: str
    password: str
    device_info: Optional[str] = None


class BootstrapIn(BaseModel):
    """一步到位：注册账号 + 创建企业 + 签发 token。仅限 dev / 首次部署用。"""
    username: str = Field(min_length=3, max_length=64)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    phone: Optional[str] = Field(default=None, max_length=20)
    enterprise_name: str = Field(min_length=1, max_length=128)
    enterprise_slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")

    @field_validator("password")
    @classmethod
    def _check_pwd(cls, v: str) -> str:
        from app.auth.security import validate_password_strength
        try:
            validate_password_strength(v)
        except ValueError as e:
            raise ValueError(str(e)) from e
        return v


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int  # 秒
    scopes: list[str]
    roles: list[str]


class RefreshIn(BaseModel):
    refresh_token: str


class LogoutIn(BaseModel):
    refresh_token: Optional[str] = None


class MeRole(BaseModel):
    id: int
    name: str
    is_builtin: bool


class MeOut(BaseModel):
    user_id: int
    username: str
    email: str
    display_name: Optional[str] = None
    avatar_url: Optional[str] = None
    email_verified: bool = False
    phone_verified: bool = False
    status: str = "active"
    last_login_at: Optional[BjDatetime] = None
    enterprise_id: int
    enterprise_name: str
    roles: list[MeRole]
    scopes: list[str]


# ============ Enterprise ============
class EnterpriseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")


class EnterpriseSelfServeIn(EnterpriseCreate):
    """自助注册企业：无企业用户拿不到 JWT（两步登录死锁），以第一步登录
    已验证的 identifier+password 作为身份证明——无状态、零 token 侵入。"""

    identifier: str = Field(min_length=1, description="用户名/邮箱/手机号")
    password: str = Field(min_length=1)


class EnterpriseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    slug: str
    owner_user_id: Optional[int]
    status: str


class MyEnterpriseOut(BaseModel):
    enterprise: EnterpriseOut
    role: Optional[str]
    joined_at: BjDatetime


# ============ Member ============
class MemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    user_id: int
    username: str
    email: str
    status: str
    role_name: Optional[str] = None
    joined_at: BjDatetime


class InviteIn(BaseModel):
    identifier: str  # username / email / phone
    role_name: str
    message: Optional[str] = None


class UpdateMemberRoleIn(BaseModel):
    role_name: str


# ============ Role ============
class RoleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    description: Optional[str]
    is_builtin: bool
    scopes: list[str] = []


class RoleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=255)
    scopes: list[str] = Field(default_factory=list)


class RoleUpdate(BaseModel):
    description: Optional[str] = None
    scopes: Optional[list[str]] = None


# ============ Permission ============
class PermissionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    scope: str
    resource: str
    action: str
    description: Optional[str] = None


# ============ Password lifecycle ============
class PasswordForgotIn(BaseModel):
    identifier: str = Field(min_length=1)  # username / email / phone


class PasswordResetIn(BaseModel):
    token: str
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _check_pwd(cls, v: str) -> str:
        from app.auth.security import validate_password_strength
        try:
            validate_password_strength(v)
        except ValueError as e:
            raise ValueError(str(e)) from e
        return v


class PasswordChangeIn(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _check_pwd(cls, v: str) -> str:
        from app.auth.security import validate_password_strength
        try:
            validate_password_strength(v)
        except ValueError as e:
            raise ValueError(str(e)) from e
        return v


class EmailVerifyIn(BaseModel):
    token: str


# ============ Profile ============
class ProfileUpdateIn(BaseModel):
    display_name: Optional[str] = Field(default=None, max_length=64)
    avatar_url: Optional[str] = Field(default=None, max_length=512)
    phone: Optional[str] = Field(default=None, max_length=20)


class UserPublicOut(BaseModel):
    """他人视角的用户信息（不含 pwd_hash / 敏感字段）。"""
    model_config = ConfigDict(from_attributes=True)
    user_id: int
    username: str
    display_name: Optional[str] = None
    avatar_url: Optional[str] = None
    status: str = "active"


# ============ Enterprise update ============
class EnterpriseUpdateIn(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    slug: Optional[str] = Field(default=None, min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")


# ============ Invitation ============
class InvitationCreateIn(BaseModel):
    invited_identifier: str = Field(min_length=1)  # email / username
    role_name: str
    message: Optional[str] = Field(default=None, max_length=512)


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    enterprise_id: int
    invited_identifier: str
    invited_user_id: Optional[int] = None
    role_name: str
    code: str
    status: str
    message: Optional[str] = None
    invited_by: int
    expires_at: BjDatetime
    accepted_at: Optional[BjDatetime] = None
    created_at: BjDatetime


# ============ Session ============
class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    is_current: bool = False  # 是否当前 token 对应的 session
    device_info: Optional[str] = None
    created_ip: Optional[str] = None
    created_ua: Optional[str] = None
    created_at: BjDatetime
    expires_at: BjDatetime


# ============ Audit ============
class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    user_id: Optional[int] = None
    enterprise_id: Optional[int] = None
    action: str
    target_type: Optional[str] = None
    target_id: Optional[int] = None
    metadata: Optional[dict] = None
    created_ip: Optional[str] = None
    created_ua: Optional[str] = None
    created_at: BjDatetime


# ============ Pagination wrapper ============
class PaginatedOut(BaseModel):
    """通用分页响应。"""
    model_config = ConfigDict(from_attributes=True)
    total: int
    page: int
    page_size: int


# ============ User Preferences / Theme (v3) ============
# 主题色严格校验：HEX 必须 #RRGGBB，rgba 必须 rgba(...) 标准格式。
# v3 区域→组件两级：18 组（v2 的 11 组 + card/status/scrollbar/spa
# + 四级按钮 buttonLight/buttonPlain/buttonPlainLight），
# 与前端 frontend/src/modules/settings/theme/schema.ts 完全镜像。
# - 颜色字段：HEX 或 rgba（按字段语义固定，extra="forbid" 拒绝未知字段）
# - radius / font：int 数值，范围对齐前端 sanitizeNumber 边界
# - shadow：float 0-1（alpha 值，前端 applyTheme 组装完整 box-shadow 表达式）
# v2 → v3 迁移策略：重置为默认（card/status/scrollbar 在 v2 时代对应组件全是硬编码，
# 无可迁移旧值）。GET 端点对 v1/v2 脏数据返 theme=None，前端 fallback DEFAULT_THEME 后 PUT 覆盖 v3。
_HEX_PATTERN = r"^#[0-9a-fA-F]{6}$"
# alpha 分支：0 / 1 / 1.0 / 0.5 / .5 合法；1.5 / 2 等越界值拒绝
_RGBA_PATTERN = r"^rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*(?:,\s*(?:0?\.\d+|[01](?:\.0+)?)\s*)?\)$"
# 颜色关键字 transparent：允许用透明"关掉"对应效果（与前端 normalizeColor 透传语义对齐，
# 目前仅 input.focus——输入栏焦点高亮可关；其余颜色字段仍严格 hex/rgba）
_HEX_OR_TRANSPARENT_PATTERN = r"^(#[0-9a-fA-F]{6}|transparent)$"
# 四级按钮组（buttonLight/Plain/PlainLight）字段值三种形态并存：
# hex（浅色预设 plain.bg）/ rgba（深色预设 tint 底）/ transparent（plainLight 底与描边），
# 不按字段语义硬分，统一联合校验（对齐前端 sanitizeHexOrRgba + transparent 白名单）
_HEX_RGBA_OR_TRANSPARENT_PATTERN = (
    r"^(#[0-9a-fA-F]{6}|rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*"
    r"(?:,\s*(?:0?\.\d+|[01](?:\.0+)?)\s*)?\)|transparent)$"
)


class PageColors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    # v3 无感退役：旧数据含 text 时 GET 校验通过（文字色已并入 messages.asst_text）；
    # 新前端 PUT 不再携带该字段
    text: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]


class HeaderColors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    title: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    border: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    # 顶栏功能按钮（搜索/用户空间/信息中心/设置/最大化/最小化）图标两态。
    # v3 无感升级：Optional 使旧 v3 数据（无此字段）GET 校验通过，
    # 前端 sanitizeTheme 对缺失值回填预设默认；新前端 PUT 恒携带完整字段
    icon: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    icon_hover: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    # 彩虹线两色 + 功能按钮 hover 底（区域解耦：独立于 accent/card 组）
    logo: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    logo_accent: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    icon_hover_bg: Optional[constr(pattern=_RGBA_PATTERN)] = None  # type: ignore[valid-type]


class SidebarColors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    muted: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    border: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    # 折叠把手（sidebar/main 边界圆钮）三态。v3 无感升级：旧数据缺失 GET 校验通过，
    # 前端 sanitizeTheme 对缺失值回填预设默认；新前端 PUT 恒携带完整字段
    fold_bg: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    fold_border: Optional[constr(pattern=_RGBA_PATTERN)] = None  # type: ignore[valid-type]
    fold_hover: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    # 分组头 hover 底 + 菜单激活两态（区域解耦：独立于 card/accent 组）
    hover_bg: Optional[constr(pattern=_RGBA_PATTERN)] = None  # type: ignore[valid-type]
    active: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    active_bg: Optional[constr(pattern=_RGBA_PATTERN)] = None  # type: ignore[valid-type]


class MessagesColors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    user_text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    user_hover: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    asst_bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    asst_text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    # 助手气泡 hover 态背景。v3 无感升级：旧数据缺失 GET 校验通过
    asst_hover: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    link: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    # 失败/警示/操作按钮/徽章（区域解耦：独立于 accent/status/card/button 组）。
    # v3 无感升级：旧数据缺失 GET 校验通过
    danger: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    warn: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    action: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    action_bg: Optional[constr(pattern=_RGBA_PATTERN)] = None  # type: ignore[valid-type]
    badge_success: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]


class InputColors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    placeholder: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    border: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    # 焦点高亮：hex 或 transparent（前端三套预设默认 transparent 关掉输入框 focus 光圈）
    focus: constr(pattern=_HEX_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    # 图标按钮/发送按钮（区域解耦：独立于 sidebar/accent/button 组）。
    # v3 无感升级：旧数据缺失 GET 校验通过
    icon: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    icon_hover_bg: Optional[constr(pattern=_RGBA_PATTERN)] = None  # type: ignore[valid-type]
    icon_hover: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    send_bg: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    send_hover: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    send_text: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]


class ButtonColors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    primary: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    hover: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]


# 四级按钮体系三组（浅实心 / 朴素 / 浅朴素），五字段同构：
# bg / bg_hover / border / text / text_hover，值形态见 _HEX_RGBA_OR_TRANSPARENT_PATTERN
class ButtonLightColors(BaseModel):
    """浅实心按钮：tint 底 + 同色系文字（选择态 / 次级强调）。"""
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    bg_hover: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    border: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    text: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    text_hover: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]


class ButtonPlainColors(BaseModel):
    """朴素按钮：实底 + 描边 + 灰文字（常规工具栏动作）。"""
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    bg_hover: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    border: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    text: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    text_hover: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]


class ButtonPlainLightColors(BaseModel):
    """浅朴素按钮：透明底 + 描边可选（低强调内联动作 / tab）。"""
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    bg_hover: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    border: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    text: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]
    text_hover: constr(pattern=_HEX_RGBA_OR_TRANSPARENT_PATTERN)  # type: ignore[valid-type]


class DialogColors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    # v3 无感升级：标题/正文文字色（旧数据缺失 GET 校验通过）
    title: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    text: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]
    border: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    overlay: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    shadow: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]


class AccentColors(BaseModel):
    """跨组件品牌语义色：按钮主色 / 链接 / logo / 危险色统一。"""
    model_config = ConfigDict(extra="forbid")
    brand: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    accent: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    danger: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    strong_border: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]


class CardColors(BaseModel):
    """卡片族通用：workspace 三卡 / 通知条目 / 弹层内卡 / 登录卡。"""
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    muted: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    border: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    hover_bg: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    tag_bg: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]


class StatusColors(BaseModel):
    """语义状态色（工具徽章完成态 / 上传徽章 / 通知 severity）。danger 复用 accent.danger。"""
    model_config = ConfigDict(extra="forbid")
    success: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    warning: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    info: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]


class ScrollbarColors(BaseModel):
    """全局滚动条：thumb 通道色 + hover 加深。"""
    model_config = ConfigDict(extra="forbid")
    thumb: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    thumb_hover: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]


class RadiusTokens(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lg: int = Field(ge=0, le=200)
    md: int = Field(ge=0, le=200)
    sm: int = Field(ge=0, le=200)
    pill: int = Field(ge=0, le=9999)


class FontTokens(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base: int = Field(ge=8, le=100)
    sm: int = Field(ge=8, le=100)
    lg: int = Field(ge=8, le=100)
    xl: int = Field(ge=8, le=100)


class ShadowTokens(BaseModel):
    """阴影强度：alpha 0-1，前端组装为 `0 8px 24px rgba(0,0,0,{alpha})`。"""
    model_config = ConfigDict(extra="forbid")
    sm: float = Field(ge=0.0, le=1.0)
    md: float = Field(ge=0.0, le=1.0)
    lg: float = Field(ge=0.0, le=1.0)


class SpaColors(BaseModel):
    """SPA 独立演示页（App.vue 登录后全屏引导页），独立于聊天面板各区域。"""
    model_config = ConfigDict(extra="forbid")
    bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    header_bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    header_title: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    header_text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    header_border: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    card_bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    card_border: constr(pattern=_RGBA_PATTERN)  # type: ignore[valid-type]
    card_title: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    card_text: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    feature_bg: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    accent: constr(pattern=_HEX_PATTERN)  # type: ignore[valid-type]
    # 退出按钮 hover（危险态）。v3 无感升级：旧数据缺失 GET 校验通过
    danger: Optional[constr(pattern=_HEX_PATTERN)] = None  # type: ignore[valid-type]


class ThemeColors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: PageColors
    header: HeaderColors
    sidebar: SidebarColors
    messages: MessagesColors
    input: InputColors
    button: ButtonColors
    # 四级按钮体系新增组（纯新增）：旧存量主题无此三组，整组 Optional 使 GET 校验
    # 通过（对齐 spa 组的 v3 无感升级模式），前端 sanitizeTheme 缺组回填预设默认；
    # 新前端 PUT 恒携带完整字段
    buttonLight: Optional[ButtonLightColors] = None
    buttonPlain: Optional[ButtonPlainColors] = None
    buttonPlainLight: Optional[ButtonPlainLightColors] = None
    dialog: DialogColors
    accent: AccentColors
    card: CardColors
    status: StatusColors
    scrollbar: ScrollbarColors
    radius: RadiusTokens
    font: FontTokens
    shadow: ShadowTokens
    # SPA 独立演示页。v3 无感升级：旧 v3 数据无此组，整组 Optional 使 GET 校验通过，
    # 前端 sanitizeTheme 对缺失组回填预设默认；新前端 PUT 恒携带完整字段
    spa: Optional[SpaColors] = None


class ThemeConfig(BaseModel):
    """主题配置：version + preset + colors 18 组（v3 区域→组件两级，含三组 Optional 无感升级组）。"""
    model_config = ConfigDict(extra="forbid")
    version: Literal[3] = 3
    preset: Literal["ocean_blue", "blue_white", "red_white", "custom"]
    colors: ThemeColors


class PreferencesOut(BaseModel):
    """GET /v1/auth/me/preferences 响应。theme 为 null 表示未配置（前端用默认主题）。"""
    model_config = ConfigDict(extra="forbid")
    theme: Optional[ThemeConfig] = None


class PreferencesThemeUpdate(BaseModel):
    """PUT /v1/auth/me/preferences/theme 请求体（完整覆盖 theme 子键）。"""
    model_config = ConfigDict(extra="forbid")
    version: Literal[3] = 3
    preset: Literal["ocean_blue", "blue_white", "red_white", "custom"]
    colors: ThemeColors


# ============ Sidebar Config (v3) ============
# 侧边栏折叠菜单配置（需求十九）。与前端 core/stores/sidebar.ts 的
# SidebarItemConfig / SidebarGroupConfig 镜像。icon 存 emoji 字符（如 '📊'），
# 后端只限长度；白名单由前端选择器保证。上限防滥用（JSON 列无长度约束）。
class SidebarItem(BaseModel):
    """侧边栏分组内的一个选项。prompt 沿用 '__ACTION__:' 协议（普通文本直接发送）。"""
    model_config = ConfigDict(extra="forbid")

    id: constr(min_length=1, max_length=64)  # type: ignore[valid-type]
    label: constr(min_length=1, max_length=64)  # type: ignore[valid-type]
    prompt: constr(min_length=0, max_length=500)  # type: ignore[valid-type]


class SidebarGroup(BaseModel):
    """侧边栏折叠分组。items 上限 20。"""
    model_config = ConfigDict(extra="forbid")

    id: constr(min_length=1, max_length=64)  # type: ignore[valid-type]
    label: constr(min_length=1, max_length=64)  # type: ignore[valid-type]
    icon: constr(min_length=1, max_length=16)  # type: ignore[valid-type]
    items: list[SidebarItem] = Field(default_factory=list, max_length=20)


class SidebarConfig(BaseModel):
    """侧边栏完整配置（分组列表，PUT 全量覆写）。上限 12 组。"""
    model_config = ConfigDict(extra="forbid")

    groups: list[SidebarGroup] = Field(default_factory=list, max_length=12)


class SidebarOut(BaseModel):
    """GET /v1/auth/me/sidebar 响应。未配置/脏数据时后端返回 DEFAULT_SIDEBAR_CONFIG。"""
    model_config = ConfigDict(extra="forbid")

    sidebar: Optional[SidebarConfig] = None


# 侧边栏默认配置：用户无 sidebar_config（新用户/清库重建/脏数据）时的服务端兜底。
# 内容取自 2026-12 定制版（宿主库 admin 用户编辑态：快捷访问 1 组 3 项）。
# 定义即 SidebarConfig 实例——模块加载期完成契约校验，常量写错 import 期即炸。
DEFAULT_SIDEBAR_CONFIG = SidebarConfig(
    groups=[
        SidebarGroup(
            id="situation",
            icon="🔍",
            label="快捷访问",
            items=[
                SidebarItem(
                    id="threat_overall",
                    label="推送最新态势",
                    prompt="调用海防智能体分析当前最新态势。",
                ),
                SidebarItem(
                    id="threat_high",
                    label="高威胁目标",
                    prompt=(
                        "对所有目标进行意图研判、威胁评估输出威胁等级为"
                        "重要或严重的目标，输出其运动特征"
                    ),
                ),
                SidebarItem(
                    id="i_my2qaeh5gus8",
                    label="无人装备状态",
                    prompt="列出当前可用的无人装备状态",
                ),
            ],
        ),
    ],
)


class SidebarUpdate(SidebarConfig):
    """PUT /v1/auth/me/sidebar 请求体（= SidebarConfig，全量覆写）。"""

