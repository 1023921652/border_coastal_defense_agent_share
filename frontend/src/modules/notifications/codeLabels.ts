// 通知业务码 → 消息中心展示标签（单一真相源）
//
// 命名规范：`域.动作.结果`（如 workspace.category.created）。字典覆盖 src 内全部
// useNotify 调用点的静态码 + theme 动态失败码（`theme.{save,reset,sync}.${detail.code}`，
// detail.code 枚举见 settings/theme/apiError.ts）；未映射码兜底原样显示——后端透传
// 新码 / 历史遗留码仍可诊断，不因字典滞后而丢信息。
//
// 漂移守护：test/modules/notifications/codeLabels.test.ts 扫描 src 断言所有静态码
// 都在本字典中——新增 useNotify 调用必须传 code 并同步本字典，否则测试红。
const CODE_LABELS: Record<string, string> = {
  // ---- auth（认证）----
  'auth.session.expired': '登录已过期',
  'auth.login.success': '登录成功',
  'auth.login.failed': '登录失败',
  'auth.login.no_enterprise': '未加入企业',
  'auth.login.unknown_error': '登录未知错误',
  'auth.bootstrap.success': '一键登录成功',
  'auth.rate_limit.exceeded': '操作过于频繁',

  // ---- theme（主题；失败码为 `theme.<动作>.${detail.code}` 动态拼接）----
  'theme.save.success': '主题保存成功',
  'theme.save.network': '主题保存失败·网络',
  'theme.save.validation_error': '主题保存失败·参数校验',
  'theme.save.unauthorized': '主题保存失败·登录过期',
  'theme.save.server_error': '主题保存失败·服务器错误',
  'theme.save.unknown': '主题保存失败·未知错误',
  'theme.reset.network': '主题重置失败·网络',
  'theme.reset.validation_error': '主题重置失败·参数校验',
  'theme.reset.unauthorized': '主题重置失败·登录过期',
  'theme.reset.server_error': '主题重置失败·服务器错误',
  'theme.reset.unknown': '主题重置失败·未知错误',
  'theme.sync.network': '主题同步失败·网络',
  'theme.sync.validation_error': '主题同步失败·参数校验',
  'theme.sync.unauthorized': '主题同步失败·登录过期',
  'theme.sync.server_error': '主题同步失败·服务器错误',
  'theme.sync.unknown': '主题同步失败·未知错误',

  // ---- chat（会话）----
  'chat.export.done': '消息导出成功',
  'chat.export.empty': '导出内容不存在',
  'chat.export.failed': '消息导出失败',
  'chat.delete.done': '消息删除成功',
  'chat.delete.empty': '删除内容不存在',
  'chat.delete.failed': '消息删除失败',
  'chat.edit.empty': '编辑内容为空',
  'chat.edit.busy': '回复进行中',
  'chat.history.doc_download_done': '文档下载成功',
  'chat.history.doc_download_empty': '文档无可下载内容',
  'chat.history.doc_download_failed': '文档下载失败',
  'chat.history.jump_out_of_range': '消息不可访问',
  'chat.history.jump_failed': '消息跳转失败',
  'chat.history.clear_done': '搜索记录已清空',

  // ---- system（系统交互）----
  'system.message.copied': '已复制',
  'system.message.copy_failed': '复制失败',
  'system.voice.mic_unavailable': '麦克风不可用',
  'system.screenshot.attached': '截图已附加',
  'system.upload.invalid_image': '图片校验未通过',

  // ---- workspace（知识空间·知识库）----
  'workspace.category.load_failed': '知识库列表加载失败',
  'workspace.category.load_content_failed': '知识库内容加载失败',
  'workspace.category.created': '知识库创建成功',
  'workspace.category.updated': '知识库更新成功',
  'workspace.category.deleted': '知识库已删除',
  'workspace.category.duplicate': '知识库重名',
  'workspace.category.conflict': '知识库操作冲突',
  'workspace.category.invalid': '知识库参数校验失败',
  'workspace.category.create_failed': '知识库创建失败',
  'workspace.category.update_failed': '知识库修改失败',
  'workspace.category.delete_failed': '知识库删除失败',
  'workspace.category.not_found': '知识库不存在',
  'workspace.category.forbidden': '无权操作知识库',

  // ---- workspace（知识空间·文件夹）----
  'workspace.folder.load_failed': '文件夹列表加载失败',
  'workspace.folder.created': '文件夹创建成功',
  'workspace.folder.renamed': '文件夹已重命名',
  'workspace.folder.moved': '文件夹已移动',
  'workspace.folder.deleted': '文件夹已删除',
  'workspace.folder.duplicate': '文件夹重名',
  'workspace.folder.nesting_exceeded': '文件夹嵌套超限',
  'workspace.folder.create_failed': '文件夹创建失败',
  'workspace.folder.rename_failed': '文件夹重命名失败',
  'workspace.folder.move_conflict': '文件夹移动冲突',
  'workspace.folder.move_failed': '文件夹移动失败',
  'workspace.folder.move_partial': '文件夹部分保存',
  'workspace.folder.delete_failed': '文件夹删除失败',
  'workspace.folder.not_found': '文件夹不存在',

  // ---- workspace（知识空间·文档/移动/导出/上传/表单）----
  'workspace.document.deleted': '文档已删除',
  'workspace.document.delete_failed': '文档删除失败',
  'workspace.document.download_failed': '文档下载失败',
  'workspace.move.cross_category': '跨知识库移动无效',
  'workspace.move.not_found': '移动目标不存在',
  'workspace.move.failed': '移动失败',
  'workspace.export.category_done': '知识库导出成功',
  'workspace.export.category_failed': '知识库导出失败',
  'workspace.export.folder_done': '文件夹导出成功',
  'workspace.export.folder_failed': '文件夹导出失败',
  'workspace.export.too_many': '导出文档过多',
  'workspace.upload.oversize': '文件超限',
  'workspace.upload.unsupported': '格式不支持',
  'workspace.upload.parse_timeout': '解析超时',
  'workspace.upload.failed': '上传失败',
  'workspace.upload.empty': '未选择文件',
  'workspace.upload.batch_done': '批量上传完成',
  'workspace.upload.batch_partial': '批量上传部分失败',
  'workspace.form.name_required': '请填写名称',
  'workspace.form.folder_name_required': '请填写文件夹名',
  'workspace.form.category_required': '请选择知识库',
  'workspace.form.no_category': '无可用知识库',
  'workspace.form.no_category_selected': '未选中知识库',
  'workspace.form.no_folder_selected': '未选中文件夹',

  // ---- prefs / models（用户偏好 / 模型用量）----
  'prefs.profile.load_failed': '偏好档案加载失败',
  'prefs.profile.applied': '偏好已应用',
  'prefs.profile.apply_failed': '偏好应用失败',
  'models.usage.load_failed': '模型用量加载失败',

  // ---- shortcuts（侧边栏快捷访问配置）----
  'shortcuts.save.done': '快捷访问已保存',
  'shortcuts.save.failed': '快捷访问保存失败',
  'shortcuts.load.failed': '快捷访问配置加载失败',

  // ---- legacy（旧版 document.* 码，前端已无产生源，DB 历史数据仍含）----
  'document.upload.success': '入库成功',
  'document.upload.failed': '入库失败',
  'document.parse.failed': '解析失败',
  'document.deduped': '文档去重',

  // ---- ops（运维：基础设施异常 + 后端 500；仅后端内部广播，消息中心「运维」tab 专查）----
  'ops.infra.mysql.unavailable': '数据库服务异常',
  'ops.infra.milvus.unavailable': '向量库服务异常',
  'ops.infra.mineru.unavailable': '文档解析服务异常',
  'ops.infra.redis.unavailable': '缓存服务异常',
  'ops.server.unhandled': '后端服务异常',
}

/**
 * 业务码转中文标签；未映射码原样返回（后端透传新码 / 未知历史码保持可诊断）。
 */
export function codeToLabel(code: string): string {
  return CODE_LABELS[code] ?? code
}
