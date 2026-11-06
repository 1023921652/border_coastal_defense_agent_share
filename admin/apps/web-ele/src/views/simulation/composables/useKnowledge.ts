import { ref } from 'vue';

import {
  fetchKnowledgeApi,
  fetchTacticsApi,
  type SimulationApi,
} from '#/api';

/**
 * 防御知识库 + 战术库加载（方案编辑下拉选项来源：装备/能力矩阵、战术多选）。
 *
 * module-level 单例缓存：CoaDialog 每次打开复用同一份，多组件共享不重复拉取。
 * GET /v1/c2/knowledge|tactics 免鉴权（部署层网络隔离的指控平台系统接口，
 * admin 经 vite proxy '^/api/v1' 直连 backend，统一信封已由拦截器解包）。
 *
 * 失败降级空清单：下拉为空但仍可手输（ElSelect filterable allow-create），
 * 不阻塞方案编辑主链路；不缓存失败态（下次调用重试）。两源各自独立降级，
 * 战术库端点故障不拖垮知识库加载（反之亦然）。
 */
const knowledge = ref<null | SimulationApi.DefenseKnowledge>(null);
const tactics = ref<SimulationApi.Tactic[]>([]);
const loaded = ref(false);
let loading: null | Promise<void> = null;

async function _load(): Promise<void> {
  await Promise.all([
    (async () => {
      try {
        const r = await fetchKnowledgeApi();
        knowledge.value = r?.data ?? null;
        loaded.value = true;
      } catch {
        knowledge.value = { units: [], capabilities: {} };
        // 失败不置 loaded——下次调用重试（避免永久空清单）
      }
    })(),
    // 战术库独立降级：失败空数组（下拉为空，行内校验兜底禁止提交）
    (async () => {
      try {
        const r = await fetchTacticsApi();
        tactics.value = r?.data ?? [];
      } catch {
        tactics.value = [];
      }
    })(),
  ]);
}

export function useKnowledge() {
  if (!loading) {
    loading = _load().finally(() => {
      loading = null;
    });
  }
  return { knowledge, loaded, tactics };
}
