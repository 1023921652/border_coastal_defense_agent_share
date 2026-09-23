"""Theme v3 schema 单测：18 组字段（与前端 theme/schema.ts 镜像）。

覆盖：合法 round-trip / 缺字段 / extra 字段 / HEX 非法 / rgba 非法 /
shadow alpha 越界 / radius 越界 / v3 新组（card / status / scrollbar）边界 /
四级按钮组（buttonLight / buttonPlain / buttonPlainLight）边界 /
版本号 v2 拒绝。纯 Pydantic 校验，不依赖 DB / HTTP。
"""
import copy

import pytest
from pydantic import ValidationError

from app.auth.schemas import PreferencesThemeUpdate, ThemeConfig

# 与前端 PRESETS.ocean_blue 对齐的合法 v3 主题
VALID_THEME = {
    "version": 3,
    "preset": "ocean_blue",
    "colors": {
        "page": {"bg": "#1a2332", "text": "#e2e8f0"},
        "header": {
            "bg": "#162030", "text": "#e2e8f0", "title": "#3b82f6", "border": "rgba(71,85,105,0.5)",
            "icon": "#94a3b8", "icon_hover": "#3b82f6",
            "logo": "#3b82f6", "logo_accent": "#38bdf8", "icon_hover_bg": "rgba(255,255,255,0.04)",
        },
        "sidebar": {
            "bg": "#1e2a3a", "text": "#e2e8f0", "muted": "#94a3b8", "border": "rgba(71,85,105,0.5)",
            "fold_bg": "#243447", "fold_border": "rgba(71,85,105,0.5)", "fold_hover": "#3b82f6",
            "hover_bg": "rgba(255,255,255,0.04)", "active": "#3b82f6", "active_bg": "rgba(59,130,246,0.1)",
        },
        "messages": {
            "user_bg": "#243447", "user_text": "#e2e8f0", "user_hover": "#2d3f54",
            "asst_bg": "#1a2332", "asst_text": "#e2e8f0", "asst_hover": "#243447", "link": "#3b82f6",
            "danger": "#ef4444", "warn": "#f59e0b", "action": "#94a3b8",
            "action_bg": "rgba(255,255,255,0.04)", "badge_success": "#10b981",
        },
        "input": {
            "bg": "#162030", "text": "#e2e8f0", "placeholder": "#64748b", "border": "rgba(71,85,105,0.5)", "focus": "#3b82f6",
            "icon": "#94a3b8", "icon_hover_bg": "rgba(255,255,255,0.04)", "icon_hover": "#3b82f6",
            "send_bg": "#3b82f6", "send_hover": "#2563eb", "send_text": "#ffffff",
        },
        "button": {"primary": "#3b82f6", "hover": "#2563eb", "text": "#ffffff"},
        # 四级按钮三组（与前端 DEFAULT_THEME / PRESETS.ocean_blue 对齐）：
        # 浅实心 tint 底 rgba、朴素半透明底、浅朴素 transparent 底——三形态并存
        "buttonLight": {
            "bg": "rgba(59,130,246,0.1)", "bg_hover": "rgba(37,99,235,0.3)",
            "border": "rgba(59,130,246,0.3)", "text": "#ffffff", "text_hover": "#ffffff",
        },
        "buttonPlain": {
            "bg": "rgba(255,255,255,0.06)", "bg_hover": "rgba(255,255,255,0.12)",
            "border": "rgba(71,85,105,0.5)", "text": "#cbd5e1", "text_hover": "#ffffff",
        },
        "buttonPlainLight": {
            "bg": "transparent", "bg_hover": "rgba(255,255,255,0.06)",
            "border": "transparent", "text": "#94a3b8", "text_hover": "#e2e8f0",
        },
        "dialog": {"bg": "#1e2a3a", "border": "rgba(71,85,105,0.5)", "overlay": "rgba(0,0,0,0.5)", "shadow": "rgba(0,0,0,0.35)"},
        "accent": {"brand": "#3b82f6", "accent": "#38bdf8", "danger": "#ef4444", "strong_border": "rgba(148,163,184,0.7)"},
        "card": {"bg": "#1e2a3a", "text": "#e2e8f0", "muted": "#94a3b8", "border": "rgba(71,85,105,0.5)", "hover_bg": "rgba(255,255,255,0.04)", "tag_bg": "rgba(59,130,246,0.15)"},
        "status": {"success": "#10b981", "warning": "#f59e0b", "info": "#3b82f6"},
        "scrollbar": {"thumb": "rgba(148,163,184,0.3)", "thumb_hover": "rgba(148,163,184,0.5)"},
        "radius": {"lg": 16, "md": 10, "sm": 6, "pill": 999},
        "font": {"base": 14, "sm": 12, "lg": 16, "xl": 18},
        "shadow": {"sm": 0.15, "md": 0.30, "lg": 0.50},
        "spa": {
            "bg": "#1a2332", "header_bg": "#162030", "header_title": "#3b82f6", "header_text": "#e2e8f0",
            "header_border": "rgba(71,85,105,0.5)", "card_bg": "#243447", "card_border": "rgba(71,85,105,0.5)",
            "card_title": "#3b82f6", "card_text": "#94a3b8", "feature_bg": "#2d3f54", "accent": "#3b82f6",
            "danger": "#ef4444",
        },
    },
}


def _clone() -> dict:
    return copy.deepcopy(VALID_THEME)


def test_valid_theme_round_trip():
    """合法完整 v3 主题：校验通过 + model_dump → model_validate 无损往返。"""
    cfg = ThemeConfig.model_validate(_clone())
    assert cfg.version == 3
    assert cfg.preset == "ocean_blue"
    assert cfg.colors.radius.pill == 999
    assert cfg.colors.shadow.md == pytest.approx(0.30)
    assert cfg.colors.card.hover_bg == "rgba(255,255,255,0.04)"
    assert cfg.colors.status.success == "#10b981"
    # round-trip：PUT 端点返回值与请求体结构一致
    again = ThemeConfig.model_validate(cfg.model_dump())
    assert again == cfg
    # PUT 请求体模型同构校验
    update = PreferencesThemeUpdate.model_validate(_clone())
    assert update.colors == cfg.colors


def test_missing_field_rejected():
    """缺字段（colors.header.bg）→ ValidationError 且 loc 含 header.bg。"""
    data = _clone()
    del data["colors"]["header"]["bg"]
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    locs = [tuple(err["loc"]) for err in exc_info.value.errors()]
    assert ("colors", "header", "bg") in locs


def test_extra_field_rejected():
    """extra 字段（colors.page.unknown）→ ValidationError（extra=forbid）。"""
    data = _clone()
    data["colors"]["page"]["unknown"] = "#000000"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["type"] == "extra_forbidden" for err in exc_info.value.errors())


def test_invalid_hex_rejected():
    """HEX 非法（#xyz123 不在 [0-9a-fA-F] 范围）→ ValidationError。"""
    data = _clone()
    data["colors"]["page"]["bg"] = "#xyz123"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any("page" in tuple(err["loc"]) for err in exc_info.value.errors())


def test_invalid_rgba_rejected():
    """rgba 缺逗号（rgba(0 0 0 0.5)）→ ValidationError。"""
    data = _clone()
    data["colors"]["header"]["border"] = "rgba(0 0 0 0.5)"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any("header" in tuple(err["loc"]) for err in exc_info.value.errors())


def test_shadow_alpha_out_of_range_rejected():
    """shadow alpha > 1.0 → ValidationError（float 0-1 约束）。"""
    data = _clone()
    data["colors"]["shadow"]["md"] = 1.5
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "shadow", "md") for err in exc_info.value.errors())


def test_radius_out_of_range_rejected():
    """radius.lg > 200 → ValidationError（int 0-200 约束）。"""
    data = _clone()
    data["colors"]["radius"]["lg"] = 201
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "radius", "lg") for err in exc_info.value.errors())


# ============ v3 新组边界（card / status / scrollbar） ============

def test_card_missing_group_rejected():
    """缺 card 整组 → ValidationError（v3 必填）。"""
    data = _clone()
    del data["colors"]["card"]
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "card") for err in exc_info.value.errors())


def test_card_extra_field_rejected():
    """card 出现未知字段 → ValidationError（extra=forbid）。"""
    data = _clone()
    data["colors"]["card"]["unknown"] = "#000000"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["type"] == "extra_forbidden" for err in exc_info.value.errors())


def test_card_hex_field_given_rgba_rejected():
    """card.text 传 rgba 字符串 → ValidationError（HEX 字段不接受 rgba）。"""
    data = _clone()
    data["colors"]["card"]["text"] = "rgba(226,232,240,1)"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "card", "text") for err in exc_info.value.errors())


def test_card_rgba_field_given_hex_rejected():
    """card.hover_bg 传 HEX → ValidationError（rgba 字段不接受 HEX）。"""
    data = _clone()
    data["colors"]["card"]["hover_bg"] = "#ffffff"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "card", "hover_bg") for err in exc_info.value.errors())


def test_status_missing_field_rejected():
    """status 缺 info → ValidationError。"""
    data = _clone()
    del data["colors"]["status"]["info"]
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert ("colors", "status", "info") in [tuple(err["loc"]) for err in exc_info.value.errors()]


def test_scrollbar_thumb_alpha_out_of_range_rejected():
    """scrollbar.thumb alpha > 1 → ValidationError（rgba 正则约束 [01].\\d+）。"""
    data = _clone()
    data["colors"]["scrollbar"]["thumb"] = "rgba(148,163,184,1.5)"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "scrollbar", "thumb") for err in exc_info.value.errors())


def test_v2_version_rejected():
    """version=2（v2 存量数据）→ ValidationError（Literal[3]，GET 端点据此返 theme=None）。"""
    data = _clone()
    data["version"] = 2
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("version",) for err in exc_info.value.errors())


def test_header_icon_optional_for_legacy_v3_data():
    """header.icon/icon_hover 缺省（v3 无感升级前的旧数据）→ 校验通过且值为 None。"""
    data = _clone()
    del data["colors"]["header"]["icon"]
    del data["colors"]["header"]["icon_hover"]
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.header.icon is None
    assert cfg.colors.header.icon_hover is None


def test_header_icon_invalid_hex_rejected():
    """header.icon 非 hex（rgba 字符串）→ ValidationError。"""
    data = _clone()
    data["colors"]["header"]["icon"] = "rgba(148,163,184,0.3)"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "header", "icon") for err in exc_info.value.errors())


def test_header_icon_hover_valid_accepted():
    """header.icon_hover 合法 hex → 校验通过。"""
    data = _clone()
    data["colors"]["header"]["icon_hover"] = "#dc2626"
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.header.icon_hover == "#dc2626"


def test_page_text_optional_for_new_put_shape():
    """page.text 缺省（新前端 PUT 形态，文字色并入 messages.asst_text）→ 校验通过且值为 None。"""
    data = _clone()
    del data["colors"]["page"]["text"]
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.page.text is None
    assert cfg.colors.page.bg == "#1a2332"


def test_sidebar_fold_optional_for_legacy_v3_data():
    """sidebar.fold_* 三字段缺省（v3 无感升级前的旧数据）→ 校验通过且值为 None。"""
    data = _clone()
    for k in ("fold_bg", "fold_border", "fold_hover"):
        del data["colors"]["sidebar"][k]
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.sidebar.fold_bg is None
    assert cfg.colors.sidebar.fold_border is None
    assert cfg.colors.sidebar.fold_hover is None


def test_sidebar_fold_border_given_hex_rejected():
    """sidebar.fold_border 传 hex（rgba 字段）→ ValidationError。"""
    data = _clone()
    data["colors"]["sidebar"]["fold_border"] = "#94a3b8"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "sidebar", "fold_border") for err in exc_info.value.errors())


def test_asst_hover_optional_for_legacy_v3_data():
    """messages.asst_hover 缺省（v3 无感升级前的旧数据）→ 校验通过且值为 None。"""
    data = _clone()
    del data["colors"]["messages"]["asst_hover"]
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.messages.asst_hover is None


def test_spa_missing_group_optional_for_legacy_v3_data():
    """缺 spa 整组（v3 无感升级前的旧数据）→ 校验通过且值为 None（前端回填预设默认）。"""
    data = _clone()
    del data["colors"]["spa"]
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.spa is None


def test_spa_invalid_hex_rejected():
    """spa.bg 非 hex（rgba 字符串）→ ValidationError。"""
    data = _clone()
    data["colors"]["spa"]["bg"] = "rgba(26,35,50,1)"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "spa", "bg") for err in exc_info.value.errors())


# ============ 区域解耦新增 20 字段（header+3 / sidebar+3 / messages+5 / input+8 / spa+1） ============

def test_region_decoupled_fields_optional_for_legacy_v3_data():
    """区域解耦 20 新字段缺省（v3 无感升级前的旧数据）→ 校验通过且值为 None。"""
    data = _clone()
    for k in ("logo", "logo_accent", "icon_hover_bg"):
        del data["colors"]["header"][k]
    for k in ("hover_bg", "active", "active_bg"):
        del data["colors"]["sidebar"][k]
    for k in ("danger", "warn", "action", "action_bg", "badge_success"):
        del data["colors"]["messages"][k]
    for k in ("icon", "icon_hover_bg", "icon_hover", "send_bg", "send_hover", "send_text"):
        del data["colors"]["input"][k]
    del data["colors"]["spa"]["danger"]
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.header.logo is None
    assert cfg.colors.header.logo_accent is None
    assert cfg.colors.header.icon_hover_bg is None
    assert cfg.colors.sidebar.hover_bg is None
    assert cfg.colors.sidebar.active is None
    assert cfg.colors.sidebar.active_bg is None
    assert cfg.colors.messages.danger is None
    assert cfg.colors.messages.warn is None
    assert cfg.colors.messages.action is None
    assert cfg.colors.messages.action_bg is None
    assert cfg.colors.messages.badge_success is None
    assert cfg.colors.input.icon is None
    assert cfg.colors.input.icon_hover_bg is None
    assert cfg.colors.input.icon_hover is None
    assert cfg.colors.input.send_bg is None
    assert cfg.colors.input.send_hover is None
    assert cfg.colors.input.send_text is None
    assert cfg.colors.spa.danger is None


def test_messages_danger_invalid_value_rejected():
    """messages.danger 非 hex（rgba 字符串，hex 字段）→ ValidationError。"""
    data = _clone()
    data["colors"]["messages"]["danger"] = "rgba(239,68,68,1)"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "messages", "danger") for err in exc_info.value.errors())


def test_input_send_bg_given_rgba_rejected():
    """input.send_bg 传 rgba（hex 字段）→ ValidationError。"""
    data = _clone()
    data["colors"]["input"]["send_bg"] = "rgba(59,130,246,1)"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "input", "send_bg") for err in exc_info.value.errors())


def test_input_icon_hover_given_rgba_rejected():
    """input.icon_hover 传 rgba（hex 字段）→ ValidationError。"""
    data = _clone()
    data["colors"]["input"]["icon_hover"] = "rgba(59,130,246,1)"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "input", "icon_hover") for err in exc_info.value.errors())


def test_input_focus_transparent_accepted():
    """input.focus='transparent'（前端预设关掉输入框焦点高亮）→ 校验通过。"""
    data = _clone()
    data["colors"]["input"]["focus"] = "transparent"
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.input.focus == "transparent"
    # PUT 请求体模型同构校验
    update = PreferencesThemeUpdate.model_validate(data)
    assert update.colors.input.focus == "transparent"


def test_input_focus_color_keyword_rejected():
    """input.focus='red'（非 hex 也非 transparent）→ ValidationError。"""
    data = _clone()
    data["colors"]["input"]["focus"] = "red"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "input", "focus") for err in exc_info.value.errors())


# ============ 四级按钮组（buttonLight / buttonPlain / buttonPlainLight） ============

def test_button_groups_missing_for_legacy_v3_data():
    """缺三级按钮整组（四级按钮上线前的存量数据）→ 校验通过且值为 None。

    GET 端点对存量主题不丢 theme=None，前端 sanitizeTheme 回填预设默认。
    """
    data = _clone()
    for k in ("buttonLight", "buttonPlain", "buttonPlainLight"):
        del data["colors"][k]
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.buttonLight is None
    assert cfg.colors.buttonPlain is None
    assert cfg.colors.buttonPlainLight is None


def test_button_plain_group_independently_optional():
    """三组独立 Optional：只缺 buttonPlain 一组 → 其余两组照常校验。"""
    data = _clone()
    del data["colors"]["buttonPlain"]
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.buttonPlain is None
    assert cfg.colors.buttonLight is not None
    assert cfg.colors.buttonPlainLight is not None


def test_button_group_extra_field_rejected():
    """buttonLight 出现未知字段 → ValidationError（extra=forbid）。"""
    data = _clone()
    data["colors"]["buttonLight"]["unknown"] = "#000000"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["type"] == "extra_forbidden" for err in exc_info.value.errors())


def test_button_group_color_keyword_rejected():
    """buttonPlain.bg='red'（非 hex/rgba/transparent）→ ValidationError。"""
    data = _clone()
    data["colors"]["buttonPlain"]["bg"] = "red"
    with pytest.raises(ValidationError) as exc_info:
        ThemeConfig.model_validate(data)
    assert any(err["loc"] == ("colors", "buttonPlain", "bg") for err in exc_info.value.errors())


def test_button_group_color_forms_accepted():
    """三形态正例：rgba（light.bg，深色预设）/ hex（plain.bg，浅色预设）/ transparent（plainLight）。"""
    data = _clone()
    data["colors"]["buttonPlain"]["bg"] = "#f5f7fa"       # 浅色预设形态（blue_white）
    data["colors"]["buttonPlain"]["text"] = "#475569"
    cfg = ThemeConfig.model_validate(data)
    assert cfg.colors.buttonLight.bg == "rgba(59,130,246,0.1)"
    assert cfg.colors.buttonPlain.bg == "#f5f7fa"
    assert cfg.colors.buttonPlainLight.bg == "transparent"
    assert cfg.colors.buttonPlainLight.border == "transparent"
    # PUT 请求体模型同构校验
    update = PreferencesThemeUpdate.model_validate(data)
    assert update.colors.buttonPlain.bg == "#f5f7fa"
    assert update.colors.buttonPlainLight.border == "transparent"
