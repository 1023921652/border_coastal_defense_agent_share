import { ref } from 'vue';

import { fetchKnowledgeApi, type SimulationApi } from '#/api';

/**
 * 防御知识库加载（方案编辑下拉选项来源：装备/能力矩阵）。
 *
 * module-level 单例缓存：CoaDialog 每次打开复用同一份，多组件共享不重复拉取。
 * GET /v1/c2/knowledge 免鉴权（部署层网络隔离的指控平台系统接口，
 * admin 经 vite proxy '^/api/v1' 直连 backend，统一信封已由拦截器解包）。
 *
 * 失败降级空清单：下拉为空但仍可手输（ElSelect filterable allow-create），
 * 不阻塞方案编辑主链路；不缓存失败态（下次调用重试）。
 * 战术库端点与 Tactic 类型已随 V1.0 契约（算子方案直推）退役。
 */
const knowledge = ref<null | SimulationApi.DefenseKnowledge>(null);
const loaded = ref(false);
let loading: null | Promise<void> = null;

async function _load(): Promise<void> {
  try {
    const r = await fetchKnowledgeApi();
    knowledge.value = r ?? null;
    loaded.value = true;
  } catch {
    knowledge.value = { units: [], capabilities: {} };
    // 失败不置 loaded——下次调用重试（避免永久空清单）
  }
}

export function useKnowledge() {
  if (!loading) {
    loading = _load().finally(() => {
      loading = null;
    });
  }
  return { knowledge, loaded };
}
