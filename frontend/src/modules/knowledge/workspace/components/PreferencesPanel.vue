<template>
  <div class="ba-v3-prefs-panel">
    <!-- 画像说明（需求 3：明示这是用户画像 + 会自动总结） -->
    <div class="ba-v3-prefs-alert">
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
           stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="10" />
        <path d="M12 16v-4" />
        <path d="M12 8h.01" />
      </svg>
      <div class="ba-v3-prefs-alert-text">
        此偏好是你的<b>用户画像</b>，帮助 AI 更懂你。系统会随对话<b>自动总结</b>更新；
        你也可以手动编辑，点「应用」后立即生效。
      </div>
    </div>

    <div class="ba-v3-prefs-body">
      <!-- 加载骨架 -->
      <div v-if="loading && profile === null" class="ba-v3-prefs-state">加载中…</div>

      <!-- 错误 + 重试 -->
      <div v-else-if="error" class="ba-v3-prefs-state">
        <div class="ba-v3-prefs-state-text">偏好档案加载失败</div>
        <button class="ba-v3-prefs-retry" @click="load">重试</button>
      </div>

      <!-- 展示态 -->
      <template v-else-if="!editing">
        <div class="ba-v3-prefs-header">
          <span class="ba-v3-prefs-updated">
            上次更新：{{ profile?.updated_at ? fmtUpdated(profile.updated_at) : '尚未生成' }}
          </span>
          <button class="ba-v3-prefs-edit-btn" @click="startEdit">
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor"
                 stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M12 20h9" />
              <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z" />
            </svg>
            编辑
          </button>
        </div>

        <!-- 偏好 md 只读渲染（html:false，用户可编辑文本禁 HTML） -->
        <div v-if="content" class="ba-v3-prefs-md" v-html="renderedContent" />
        <div v-else class="ba-v3-prefs-empty">
          <div class="ba-v3-prefs-empty-icon">👤</div>
          <div>暂无画像，对话积累后将自动生成</div>
        </div>
      </template>

      <!-- 编辑态 -->
      <template v-else>
        <el-input
          v-model="draft"
          type="textarea"
          :rows="12"
          :maxlength="maxChars"
          show-word-limit
          resize="vertical"
          placeholder="以 markdown 记录你的偏好画像（角色职责 / 关注域与装备 / 业务习惯 / 语言与格式偏好…）"
        />
        <div class="ba-v3-prefs-hint">
          应用将全量覆写档案（包括期间系统可能自动总结更新的内容）；清空全部内容并应用 = 停用偏好
        </div>
        <div class="ba-v3-prefs-actions">
          <el-button :disabled="applying" @click="cancelEdit">取消</el-button>
          <el-button type="primary" :loading="applying" @click="apply">应用</el-button>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import MarkdownIt from 'markdown-it'
import { useNotify } from '@/core/notify'
import { getPreferenceProfile, putPreferenceProfile } from '../../api'
import type { PreferenceProfile } from '../../types'

const notify = useNotify()

const profile = ref<PreferenceProfile | null>(null)
const loading = ref(false)
const error = ref(false)

// 编辑态（编辑期间持 GET 时刻快照，PUT 全量覆写 = 后写赢，手动优先）
const editing = ref(false)
const draft = ref('')
const applying = ref(false)

const content = computed(() => profile.value?.content ?? '')
const maxChars = computed(() => profile.value?.max_chars || 2000)

// 偏好档案是用户可编辑文本：渲染器必须 html:false（禁 HTML 输入，防注入）
// 与链接强制新窗口（与 chat useMarkdown / knowledge useDocumentMarkdown 安全约定一致）；
// 不复用两者是为守住「用户输入永不走 html:true 渲染器」红线（useDocumentMarkdown 注释明令禁止）
const _md = new MarkdownIt({ html: false, linkify: true, breaks: true })
{
  const defaultRender =
    _md.renderer.rules.link_open ||
    ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))
  _md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
    const targetIndex = tokens[idx].attrIndex('target')
    if (targetIndex < 0) {
      tokens[idx].attrPush(['target', '_blank'])
      tokens[idx].attrPush(['rel', 'noopener noreferrer'])
    } else {
      tokens[idx].attrs![targetIndex][1] = '_blank'
    }
    return defaultRender(tokens, idx, options, env, self)
  }
}
const renderedContent = computed(() => (content.value ? _md.render(content.value) : ''))

// "2026-08-25 14:03:00+08:00" → "08-25 14:03"（与 ModelsPanel fmtUpdated 同格式）
function fmtUpdated(s: string): string {
  const m = /^(\d{4})-(\d{2}-\d{2}) (\d{2}:\d{2})/.exec(s)
  return m ? `${m[2]} ${m[3]}` : s
}

async function load(): Promise<void> {
  loading.value = true
  error.value = false
  try {
    const p = await getPreferenceProfile()
    if (p === null) throw new Error('request failed')
    profile.value = p
  } catch (e) {
    console.error('[PreferencesPanel] load profile failed:', e)
    error.value = true
    notify.error('偏好档案加载失败', { category: 'workspace', code: 'prefs.profile.load_failed' })
  } finally {
    loading.value = false
  }
}

function startEdit(): void {
  draft.value = content.value
  editing.value = true
}

function cancelEdit(): void {
  editing.value = false
  draft.value = ''
}

async function apply(): Promise<void> {
  applying.value = true
  try {
    profile.value = await putPreferenceProfile(draft.value)
    editing.value = false
    notify.success('偏好已应用，下一次对话即生效', { category: 'workspace', code: 'prefs.profile.applied' })
  } catch (e) {
    // 失败保持编辑态不丢输入；413 超限等错误信息由 ApiError message 带出
    console.error('[PreferencesPanel] apply profile failed:', e)
    notify.error('应用失败，请稍后重试', { category: 'workspace', code: 'prefs.profile.apply_failed' })
  } finally {
    applying.value = false
  }
}

onMounted(load)
</script>

<style scoped lang="scss">
.ba-v3-prefs-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

// 画像说明条（info 级）
.ba-v3-prefs-alert {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  margin: 12px 16px 0;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 25%, transparent);
  border-radius: 6px;
  background: color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 8%, transparent);
  color: var(--ba-card-text);
  font-size: 12px;
  line-height: 1.6;

  svg {
    flex-shrink: 0;
    margin-top: 2px;
    color: var(--ba-accent-brand, #3b82f6);
  }

  b {
    font-weight: 600;
  }
}

.ba-v3-prefs-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 16px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ba-v3-prefs-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: var(--ba-card-muted);
  font-size: 13px;
}

.ba-v3-prefs-retry {
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-text);
  padding: 5px 18px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;

  &:hover {
    border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
  }
}

.ba-v3-prefs-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.ba-v3-prefs-updated {
  font-size: 12px;
  color: var(--ba-card-muted);
}

.ba-v3-prefs-edit-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-muted);
  padding: 4px 10px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;

  &:hover {
    border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
  }
}

// 偏好 md 档案卡片
.ba-v3-prefs-md {
  background: var(--ba-card-hover-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: 8px;
  padding: 14px 16px;
  font-size: 13px;
  color: var(--ba-card-text);
  line-height: 1.7;

  :deep(h2) {
    font-size: 14px;
    font-weight: 600;
    margin: 14px 0 6px;
    color: var(--ba-card-text);

    &:first-child {
      margin-top: 0;
    }
  }

  :deep(h3) {
    font-size: 13px;
    font-weight: 600;
    margin: 10px 0 4px;
  }

  :deep(p) {
    margin: 0 0 6px;

    &:last-child {
      margin-bottom: 0;
    }
  }

  :deep(ul),
  :deep(ol) {
    margin: 4px 0 6px;
    padding-left: 20px;
  }

  :deep(li) {
    margin: 2px 0;
  }

  :deep(table) {
    border-collapse: collapse;
    margin: 6px 0;
  }

  :deep(td),
  :deep(th) {
    border: 1px solid var(--ba-sidebar-border);
    padding: 4px 8px;
    font-size: 13px;
  }

  :deep(a) {
    color: var(--ba-accent-brand, #3b82f6);
  }

  :deep(code) {
    background: var(--ba-card-tag-bg);
    padding: 1px 4px;
    border-radius: 3px;
    font-size: 12px;
  }
}

.ba-v3-prefs-empty {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: var(--ba-card-muted);
  font-size: 13px;
}

.ba-v3-prefs-empty-icon {
  font-size: 40px;
}

.ba-v3-prefs-hint {
  color: var(--ba-card-muted);
  font-size: 12px;
}

.ba-v3-prefs-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
