// knowledge 模块公共面（父模块组合两个子模块；兄弟共享端点在 ./api.ts）
export * from './types'
export { useWorkspaceStore, WorkspacePanel, WorkspaceToggle } from './workspace'
export { useDocumentDialogStore, DocumentDialog } from './document'
