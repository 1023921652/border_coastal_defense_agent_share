// app 壳域类型（embed SDK 选项）
// 各业务域类型见 modules/<域>/types.ts；主题类型见 modules/settings/theme/schema.ts；
// sidebar 配置类型已迁 core/stores/sidebar.ts（需求十九动态化）

// ============ embed SDK ============
export interface DefenseAssistantOptions {
  apiUrl?: string
  tenant?: string
  token?: string
  primaryColor?: string
  mount?: string | HTMLElement  // 默认 body
}
