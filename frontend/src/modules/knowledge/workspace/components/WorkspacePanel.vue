<template>
  <div class="ba-v3-workspace-panel">
    <!-- 顶部工具栏：第一行 -->
    <div class="ba-v3-workspace-toolbar">
      <div class="ba-v3-workspace-toolbar-title">
        <svg
          viewBox="0 0 24 24"
          width="18"
          height="18"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
        >
          <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" />
        </svg>
        <span>用户空间</span>
      </div>
      <button
        class="ba-v3-workspace-close"
        title="关闭（Esc）"
        aria-label="关闭"
        @click="ui.setView('chat')"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <line x1="18" y1="6" x2="6" y2="18" />
          <line x1="6" y1="6" x2="18" y2="18" />
        </svg>
      </button>
    </div>

    <!-- 第二行：Tab 切换 -->
    <TabBar v-model="workspace.currentTab" @update:model-value="workspace.setTab" />

    <!-- 知识库 tab -->
    <div v-if="workspace.currentTab === 'knowledge'" class="ba-v3-workspace-content">
      <Breadcrumb
        :items="workspace.breadcrumb"
        @navigate="onBreadcrumbNavigate"
        @back="onBreadcrumbBack"
      />

      <!-- 操作区 -->
      <div class="ba-v3-workspace-actions">
        <button v-if="workspace.layer === 'categories'" class="ba-v3-ws-btn" @click="showCreateCategory = true">
          + 新建知识库
        </button>
        <button
          v-if="workspace.layer === 'category_detail' && workspace.currentCategoryId !== 'uncategorized'"
          class="ba-v3-ws-btn"
          @click="showCreateFolder = true"
        >
          + 新建文件夹
        </button>
        <label v-if="workspace.layer !== 'categories' && uploadAllowed" class="ba-v3-ws-btn ba-v3-ws-upload">
          <input
            type="file"
            hidden
            accept=".pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt,.md,.txt"
            @change="onFileSelected"
          />
          <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M12 4v12m0-12l-4 4m4-4l4 4M4 20h16" />
          </svg>
          上传文档
        </label>
      </div>

      <!-- 列表区（含拖拽监听 + 键盘漫游：tabindex 容器聚焦后方向键导航） -->
      <div
        class="ba-v3-workspace-list"
        tabindex="0"
        role="listbox"
        aria-label="工作空间条目列表"
        :aria-activedescendant="
          roving.activeIndex.value >= 0 ? rovingItemId(roving.activeIndex.value) : undefined
        "
        @keydown="onListKeydown"
        @dragover.prevent="uploadAllowed && (isDragOver = true)"
        @dragleave="isDragOver = false"
        @drop.prevent="onDrop"
        :class="{ 'ba-v3-drag-over': isDragOver }"
      >
        <div v-if="workspace.loading" class="ba-v3-ws-empty">加载中...</div>

        <!-- 层级 1：知识库列表 -->
        <template v-else-if="workspace.layer === 'categories'">
          <div v-if="!workspace.categories.length" class="ba-v3-ws-empty">
            暂无知识库，点击「新建」开始
          </div>
          <!-- id/role/class 经 attrs 继承落到卡片根元素（单根组件） -->
          <CategoryCard
            v-for="(c, i) in workspace.categories"
            :key="c.id"
            :id="rovingItemId(i)"
            :class="{ 'is-roving-active': i === roving.activeIndex.value }"
            role="option"
            :aria-selected="i === roving.activeIndex.value"
            :category="c"
            @open="workspace.navigateToCategory"
            @edit="onEditCategory"
            @export="onExportCategory"
            @delete="onDeleteCategory"
          />
        </template>

        <!-- 层级 2：知识库详情（文件夹 + 根文档） -->
        <template v-else-if="workspace.layer === 'category_detail'">
          <div
            v-if="!workspace.folders.length && !workspace.documents.length"
            class="ba-v3-ws-empty"
          >
            {{ workspace.currentCategoryId === 'uncategorized' ? '暂无未分类文档' : '知识库为空，上传文档或拖拽文件到此' }}
          </div>
          <FolderCard
            v-for="(f, i) in workspace.folders"
            :key="`f-${f.id}`"
            :id="rovingItemId(i)"
            :class="{ 'is-roving-active': i === roving.activeIndex.value }"
            role="option"
            :aria-selected="i === roving.activeIndex.value"
            :folder="f"
            @open="workspace.navigateToFolder"
            @edit="onEditFolder"
            @export="onExportFolder"
            @delete="onDeleteFolder"
          />
          <!-- documents 漫游索引接续 folders（与 rovingItems computed 顺序一致） -->
          <DocumentCard
            v-for="(d, i) in workspace.documents"
            :key="`d-${d.document_id}`"
            :id="rovingItemId(workspace.folders.length + i)"
            :class="{ 'is-roving-active': workspace.folders.length + i === roving.activeIndex.value }"
            role="option"
            :aria-selected="workspace.folders.length + i === roving.activeIndex.value"
            :document="d"
            @preview="workspace.openPreview"
            @edit="onEditDocument"
            @download="onDownloadDoc"
            @delete="onDeleteDoc"
          />
        </template>

        <!-- 层级 3：文件夹详情（仅文档） -->
        <template v-else-if="workspace.layer === 'folder_detail'">
          <div v-if="!workspace.documents.length" class="ba-v3-ws-empty">
            文件夹为空，拖拽文件到此上传
          </div>
          <DocumentCard
            v-for="(d, i) in workspace.documents"
            :key="`d-${d.document_id}`"
            :id="rovingItemId(i)"
            :class="{ 'is-roving-active': i === roving.activeIndex.value }"
            role="option"
            :aria-selected="i === roving.activeIndex.value"
            :document="d"
            @preview="workspace.openPreview"
            @edit="onEditDocument"
            @download="onDownloadDoc"
            @delete="onDeleteDoc"
          />
        </template>
      </div>
    </div>

    <!-- 快捷访问 tab（侧边栏折叠菜单配置：分组/选项/图标增删改，保存落库） -->
    <ShortcutsPanel v-else-if="workspace.currentTab === 'shortcuts'" />

    <!-- 用户偏好 tab（画像展示 / 手动编辑 / 应用） -->
    <PreferencesPanel v-else-if="workspace.currentTab === 'preferences'" />

    <!-- 模型 tab（enterpriseUsage 由 app 层 Panel 依据 usage:enterprise scope 注入） -->
    <ModelsPanel
      v-else-if="workspace.currentTab === 'models'"
      :enterprise-usage="enterpriseUsage"
    />
  </div>

  <!-- 新建知识库 弹窗（code 后端自动生成，前端不传） -->
  <el-dialog
    v-model="showCreateCategory"
    title="新建知识库"
    width="420px"
    append-to-body
    @open="onDialogSuspend"
    @close="onDialogResume"
  >
    <el-form label-width="80px" label-position="left">
      <el-form-item label="名称">
        <el-input v-model="newCategory.name" placeholder="显示名（中文）" />
      </el-form-item>
      <el-form-item label="描述">
        <el-input v-model="newCategory.description" type="textarea" :rows="2" />
      </el-form-item>
      <el-form-item label="可见性">
        <el-radio-group v-model="newCategory.visibility">
          <el-radio value="private">私有（仅自己）</el-radio>
          <el-radio value="public">公开（同企业）</el-radio>
        </el-radio-group>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="showCreateCategory = false">取消</el-button>
      <el-button type="primary" @click="onCreateCategory">创建</el-button>
    </template>
  </el-dialog>

  <!-- 新建文件夹 弹窗（不指定 visibility：自动继承父知识库） -->
  <el-dialog
    v-model="showCreateFolder"
    title="新建文件夹"
    width="380px"
    append-to-body
    @open="onDialogSuspend"
    @close="onDialogResume"
  >
    <el-form label-width="80px" label-position="left">
      <el-form-item label="名称">
        <el-input v-model="newFolder.name" placeholder="文件夹名" />
      </el-form-item>
      <!--
            <el-form-item label="可见性">
              <span class="ba-v3-ws-hint">继承父知识库设置</span>
            </el-form-item>
                        -->
    </el-form>
    <template #footer>
      <el-button @click="showCreateFolder = false">取消</el-button>
      <el-button type="primary" @click="onCreateFolder">创建</el-button>
    </template>
  </el-dialog>

  <!-- 编辑知识库 弹窗（预填当前值；code 不可改，故不暴露） -->
  <el-dialog
    v-model="showEditCategory"
    title="编辑知识库"
    width="420px"
    append-to-body
    @open="onDialogSuspend"
    @close="onDialogResume"
  >
    <el-form label-width="80px" label-position="left">
      <el-form-item label="名称">
        <el-input v-model="editCategoryForm.name" placeholder="显示名（中文）" />
      </el-form-item>
      <el-form-item label="描述">
        <el-input v-model="editCategoryForm.description" type="textarea" :rows="2" />
      </el-form-item>
      <el-form-item label="可见性">
        <el-radio-group v-model="editCategoryForm.visibility">
          <el-radio value="private">私有（仅自己）</el-radio>
          <el-radio value="public">公开（同企业）</el-radio>
        </el-radio-group>
        <div class="ba-v3-ws-hint">修改可见性将自动同步到旗下所有文件夹</div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="showEditCategory = false">取消</el-button>
      <el-button type="primary" @click="onSubmitEditCategory">保存</el-button>
    </template>
  </el-dialog>

  <!-- 移动文档 弹窗（目标知识库 + 两级文件夹联动；文档也可留在根目录） -->
  <el-dialog
    v-model="showMoveDoc"
    :title="`移动文档：${moveDocForm.title}`"
    width="440px"
    append-to-body
    @open="onDialogSuspend"
    @close="onDialogResume"
  >
    <el-form label-width="80px" label-position="left">
      <el-form-item label="知识库">
        <el-select
          v-model="moveDocForm.categoryId"
          class="ba-v3-move-select"
          placeholder="选择目标知识库"
          popper-class="ba-v3-move-popper"
          @change="onMoveDocCategoryChange"
        >
          <el-option
            v-for="c in movableCategories"
            :key="c.id"
            :label="c.name"
            :value="c.id"
          />
        </el-select>
        <div v-if="moveDocForm.categoryId === null" class="ba-v3-ws-hint">
          当前位于「未分类」，移动后将归入所选知识库
        </div>
      </el-form-item>
      <el-form-item label="文件夹">
        <el-select
          v-model="moveDocForm.topFolderId"
          class="ba-v3-move-select"
          clearable
          placeholder="知识库根目录"
          :disabled="typeof moveDocForm.categoryId !== 'number'"
          :loading="moveDocLoadingFolders"
          popper-class="ba-v3-move-popper"
          @change="onMoveDocTopFolderChange"
        >
          <el-option
            v-for="f in moveDocFolders"
            :key="f.id"
            :label="f.name"
            :value="f.id"
          />
        </el-select>
      </el-form-item>
      <el-form-item v-if="moveDocSubFolders.length" label="子文件夹">
        <el-select
          v-model="moveDocForm.subFolderId"
          class="ba-v3-move-select"
          clearable
          placeholder="保持在所选文件夹内"
          popper-class="ba-v3-move-popper"
        >
          <el-option
            v-for="f in moveDocSubFolders"
            :key="f.id"
            :label="f.name"
            :value="f.id"
          />
        </el-select>
      </el-form-item>
      <div class="ba-v3-ws-hint">两级文件夹均留空 = 移到知识库根目录</div>
    </el-form>
    <template #footer>
      <el-button @click="showMoveDoc = false">取消</el-button>
      <el-button type="primary" :loading="moveDocSubmitting" @click="onSubmitMoveDoc">
        移动
      </el-button>
    </template>
  </el-dialog>

  <!-- 编辑文件夹 弹窗（改名 + 移动到其他知识库根层；先改名后移动） -->
  <el-dialog
    v-model="showEditFolder"
    title="编辑文件夹"
    width="420px"
    append-to-body
    @open="onDialogSuspend"
    @close="onDialogResume"
  >
    <el-form label-width="80px" label-position="left">
      <el-form-item label="名称">
        <el-input v-model="editFolderForm.name" placeholder="文件夹名" />
      </el-form-item>
      <el-form-item label="目标知识库">
        <el-select
          v-model="editFolderForm.categoryId"
          class="ba-v3-move-select"
          placeholder="选择目标知识库"
          popper-class="ba-v3-move-popper"
        >
          <el-option
            v-for="c in movableCategories"
            :key="c.id"
            :label="c.name"
            :value="c.id"
          />
        </el-select>
        <div class="ba-v3-ws-hint">
          更换知识库后文件夹位于其根目录，子文件夹与文档完整跟随
        </div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="showEditFolder = false">取消</el-button>
      <el-button type="primary" :loading="editFolderSubmitting" @click="onSubmitEditFolder">
        保存
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, onMounted, watch } from 'vue'
import { useWorkspaceStore } from '../store'
import { useNotify } from '@/core/notify'
import { useUiStore } from '@/core/stores/ui'
import { pushSuspend, popSuspend } from '@/core/keyboard/registry'
import { useRovingList } from '@/core/keyboard'
import TabBar from './TabBar.vue'
import ModelsPanel from './ModelsPanel.vue'
import PreferencesPanel from './PreferencesPanel.vue'
import ShortcutsPanel from './ShortcutsPanel.vue'
import Breadcrumb from './Breadcrumb.vue'
import CategoryCard from './CategoryCard.vue'
import FolderCard from './FolderCard.vue'
import DocumentCard from './DocumentCard.vue'
import * as wsApi from '../../api'
import type { MineruCategory, MineruDocument, MineruFolder } from '../../types'

const workspace = useWorkspaceStore()
const ui = useUiStore()
const notify = useNotify()

defineProps<{
  enterpriseUsage?: { enabled: boolean; enterpriseId: number }
}>()

// EP el-dialog（append-to-body 挂 body 顶层，不进 registry 调度）：打开期间挂起
// 低优先级快捷键，防 Ctrl+B / Ctrl+1-5 穿透误触（与 core/confirm-box.ts 同策略）。
// 5 个 dialog 共享同一 suspend id（同时至多开一个），Set 幂等无泄漏
function onDialogSuspend(): void {
  pushSuspend('ws-el-dialog')
}
function onDialogResume(): void {
  popSuspend('ws-el-dialog')
}

// 弹窗状态
const showCreateCategory = ref(false)
const showCreateFolder = ref(false)
const newCategory = ref<{ name: string; description: string; visibility: 'private' | 'public' }>({
  name: '',
  description: '',
  visibility: 'private',
})
const newFolder = ref<{ name: string }>({
  name: '',
})

// 编辑知识库 状态（预填当前值）
const showEditCategory = ref(false)
const editCategoryForm = ref<{
  id: number | null
  name: string
  description: string
  visibility: 'private' | 'public'
}>({
  id: null,
  name: '',
  description: '',
  visibility: 'private',
})

// 移动文档 状态（目标知识库 + 两级文件夹联动）
const showMoveDoc = ref(false)
const moveDocForm = ref<{
  docId: number
  title: string
  categoryId: number | null
  topFolderId: number | null
  subFolderId: number | null
}>({
  docId: 0,
  title: '',
  categoryId: null,
  topFolderId: null,
  subFolderId: null,
})
const moveDocFolders = ref<MineruFolder[]>([])
const moveDocSubFolders = ref<MineruFolder[]>([])
const moveDocLoadingFolders = ref(false)
const moveDocSubmitting = ref(false)

// 编辑文件夹 状态（改名 + 跨知识库移动）
const showEditFolder = ref(false)
const editFolderForm = ref<{
  id: number | null
  name: string
  categoryId: number | null
}>({
  id: null,
  name: '',
  categoryId: null,
})
const editFolderSubmitting = ref(false)
// 提交时与原值比对，只下发真正变化的请求（先改名后移动）
let _editFolderOrig: { name: string; categoryId: number } | null = null

// 移动目标下拉选项：过滤虚拟「未分类」条目（后端 target_category_id ge=1 不接受）
const movableCategories = computed(() =>
  workspace.categories.filter((c) => !c.is_virtual),
)

// 「未分类」虚拟条目：禁用上传入口（按钮 + 拖拽），与「未分类仅做归置/移动」语义一致
const uploadAllowed = computed(() => workspace.currentCategoryId !== 'uncategorized')

// 拖放
const isDragOver = ref(false)

// 首次进入工作空间：seed-defaults + 加载知识库列表
// （替代原 store.open() 的初始化逻辑；KeepAlive 缓存后不会重复执行）
let _initialized = false
onMounted(() => {
  if (_initialized) return
  _initialized = true
  void workspace.ensureSeedDefaults()
  void workspace.refreshCategories()
})

// ==========================================
// 三级列表键盘漫游（焦点留容器 + aria-activedescendant 指向子项）
// ↑/↓/Home/End 移动高亮，Enter/Space 打开，F2 编辑，Delete 删除，
// Backspace 返回上级，Ctrl+N 按层级新建
// ==========================================
type RovingItem =
  | { kind: 'category'; data: MineruCategory }
  | { kind: 'folder'; data: MineruFolder }
  | { kind: 'document'; data: MineruDocument }

// 当前层级可漫游条目（顺序与模板渲染一致：category_detail 层 folders 在前 documents 在后）
const rovingItems = computed<RovingItem[]>(() => {
  if (workspace.layer === 'categories') {
    return workspace.categories.map((c): RovingItem => ({ kind: 'category', data: c }))
  }
  if (workspace.layer === 'category_detail') {
    return [
      ...workspace.folders.map((f): RovingItem => ({ kind: 'folder', data: f })),
      ...workspace.documents.map((d): RovingItem => ({ kind: 'document', data: d })),
    ]
  }
  return workspace.documents.map((d): RovingItem => ({ kind: 'document', data: d }))
})

function rovingItemId(i: number): string {
  return `ba-v3-ws-item-${i}`
}

function activateRovingItem(i: number): void {
  const item = rovingItems.value[i]
  if (!item) return
  if (item.kind === 'category') {
    workspace.navigateToCategory(item.data.is_virtual ? 'uncategorized' : item.data.id)
  } else if (item.kind === 'folder') {
    workspace.navigateToFolder(item.data.id)
  } else {
    workspace.openPreview(item.data.document_id)
  }
}

function editRovingItem(item: RovingItem): void {
  if (item.kind === 'category') onEditCategory(item.data)
  else if (item.kind === 'folder') onEditFolder(item.data)
  else onEditDocument(item.data)
}

function deleteRovingItem(item: RovingItem): void {
  if (item.kind === 'category') onDeleteCategory(item.data)
  else if (item.kind === 'folder') onDeleteFolder(item.data)
  else onDeleteDoc(item.data)
}

const roving = useRovingList({
  count: () => rovingItems.value.length,
  onActivate: activateRovingItem,
})

// 层级切换后原索引指向不同条目：重置回未漫游态（setActiveIndex 会 clamp 负数，须走 reset）
watch(
  () => workspace.layer,
  () => roving.reset(),
)

function onListKeydown(e: KeyboardEvent) {
  if (roving.handleKeydown(e)) {
    e.preventDefault()
    return
  }
  const active = rovingItems.value[roving.activeIndex.value]
  switch (e.key) {
    case 'Delete':
      if (active) {
        e.preventDefault()
        deleteRovingItem(active)
      }
      break
    case 'F2':
      if (active) {
        e.preventDefault()
        editRovingItem(active)
      }
      break
    case 'Backspace':
      e.preventDefault()
      onBreadcrumbBack()
      break
    case 'n':
    case 'N':
      // Ctrl+N / Cmd+N 按层级新建（与操作区按钮一致；folder_detail 层无新建入口）
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault()
        if (workspace.layer === 'categories') {
          showCreateCategory.value = true
        } else if (
          workspace.layer === 'category_detail' &&
          workspace.currentCategoryId !== 'uncategorized'
        ) {
          showCreateFolder.value = true
        }
      }
      break
  }
}

// ==========================================
// 面包屑导航
// ==========================================
function onBreadcrumbNavigate(item: { layer: typeof workspace.layer }) {
  if (item.layer === 'categories') {
    workspace.navigateToCategories()
  } else if (item.layer === 'category_detail') {
    if (workspace.currentCategoryId) {
      workspace.navigateToCategory(workspace.currentCategoryId)
    }
  }
}

function onBreadcrumbBack() {
  if (workspace.layer === 'folder_detail') {
    if (workspace.currentCategoryId) {
      workspace.navigateToCategory(workspace.currentCategoryId)
    } else {
      workspace.navigateToCategories()
    }
  } else if (workspace.layer === 'category_detail') {
    workspace.navigateToCategories()
  }
}

// ==========================================
// 新建
// ==========================================
async function onCreateCategory() {
  if (!newCategory.value.name.trim()) {
    notify.warning('请填写名称', { category: 'workspace', code: 'workspace.form.name_required' })
    return
  }
  // 本地预检（快速反馈）：trim 后与已加载列表精确比对。
  // 非权威——他人 private 库不在可见列表，漏检由后端 409 category_name_taken 兜底。
  const name = newCategory.value.name.trim()
  if (workspace.categories.some((c) => c.name === name)) {
    notify.warning('同名知识库已存在，请更换名称', { category: 'workspace', code: 'workspace.category.duplicate' })
    return
  }
  const cat = await workspace.createCategory({
    name,
    description: newCategory.value.description || undefined,
    visibility: newCategory.value.visibility,
  })
  if (cat) {
    showCreateCategory.value = false
    newCategory.value = { name: '', description: '', visibility: 'private' }
  }
}

async function onCreateFolder() {
  if (!newFolder.value.name || typeof workspace.currentCategoryId !== 'number') {
    notify.warning('请填写文件夹名', { category: 'workspace', code: 'workspace.form.folder_name_required' })
    return
  }
  const folder = await workspace.createFolder({
    category_id: workspace.currentCategoryId,
    parent_folder_id: null,
    name: newFolder.value.name,
  })
  if (folder) {
    showCreateFolder.value = false
    newFolder.value = { name: '' }
  }
}

// ==========================================
// 编辑知识库
// ==========================================
function onEditCategory(c: MineruCategory) {
  editCategoryForm.value = {
    id: c.id,
    name: c.name,
    description: c.description || '',
    visibility: c.visibility,
  }
  showEditCategory.value = true
}

async function onSubmitEditCategory() {
  if (!editCategoryForm.value.id) {
    notify.error('编辑异常：未选中知识库，请关闭后重试', { category: 'workspace', code: 'workspace.form.no_category_selected' })
    return
  }
  if (!editCategoryForm.value.name.trim()) {
    notify.warning('请填写名称', { category: 'workspace', code: 'workspace.form.name_required' })
    return
  }
  // 本地预检：排除自身（改回原名合法）；他人 private 库漏检由后端 409 兜底
  const name = editCategoryForm.value.name.trim()
  if (workspace.categories.some((c) => c.id !== editCategoryForm.value.id && c.name === name)) {
    notify.warning('同名知识库已存在，请更换名称', { category: 'workspace', code: 'workspace.category.duplicate' })
    return
  }
  const cat = await workspace.editCategory(editCategoryForm.value.id, {
    name,
    description: editCategoryForm.value.description || null,
    visibility: editCategoryForm.value.visibility,
  })
  if (cat) {
    showEditCategory.value = false
    editCategoryForm.value = {
      id: null,
      name: '',
      description: '',
      visibility: 'private',
    }
  }
}

// ==========================================
// 移动文档
// ==========================================
async function onEditDocument(d: MineruDocument) {
  moveDocForm.value = {
    docId: d.document_id,
    title: d.document_title,
    categoryId: d.category_id ?? null,
    topFolderId: null,
    subFolderId: null,
  }
  moveDocFolders.value = []
  moveDocSubFolders.value = []
  showMoveDoc.value = true
  // 深层浏览时 store 里可能没有最新分类列表，后台补一次（不阻塞弹窗）
  if (!workspace.categories.length) void workspace.refreshCategories()
  // 预填当前位置：getFolder 权威取层级（不依赖当前层已加载的列表）
  if (d.folder_id != null) {
    try {
      const f = await wsApi.getFolder(d.folder_id)
      // 弹窗打开期间可能已被切换到其他文档，仅当仍指向本文档时应用预填
      if (moveDocForm.value.docId !== d.document_id) return
      if (f.parent_folder_id) {
        moveDocForm.value.topFolderId = f.parent_folder_id
        moveDocForm.value.subFolderId = f.id
      } else {
        moveDocForm.value.topFolderId = f.id
      }
    } catch (e) {
      console.error('[WorkspacePanel] getFolder prefetch failed:', e)
    }
  }
  await loadMoveDocTopFolders()
}

async function onMoveDocCategoryChange() {
  moveDocForm.value.topFolderId = null
  moveDocForm.value.subFolderId = null
  moveDocSubFolders.value = []
  await loadMoveDocTopFolders()
}

async function onMoveDocTopFolderChange() {
  moveDocForm.value.subFolderId = null
  await loadMoveDocSubFolders()
}

async function loadMoveDocTopFolders() {
  const catId = moveDocForm.value.categoryId
  moveDocFolders.value = []
  if (typeof catId !== 'number') return
  moveDocLoadingFolders.value = true
  try {
    moveDocFolders.value = await wsApi.listFolders(catId, null)
    if (moveDocForm.value.topFolderId) await loadMoveDocSubFolders()
  } catch (e) {
    console.error('[WorkspacePanel] listFolders failed:', e)
    notify.error('加载文件夹列表失败', { category: 'workspace', code: 'workspace.folder.load_failed' })
  } finally {
    moveDocLoadingFolders.value = false
  }
}

async function loadMoveDocSubFolders() {
  const catId = moveDocForm.value.categoryId
  const topId = moveDocForm.value.topFolderId
  moveDocSubFolders.value = []
  if (typeof catId !== 'number' || !topId) return
  try {
    moveDocSubFolders.value = await wsApi.listFolders(catId, topId)
  } catch (e) {
    console.error('[WorkspacePanel] listFolders(sub) failed:', e)
  }
}

async function onSubmitMoveDoc() {
  const f = moveDocForm.value
  if (typeof f.categoryId !== 'number') {
    notify.warning('请选择目标知识库', { category: 'workspace', code: 'workspace.form.category_required' })
    return
  }
  const folderId = f.subFolderId ?? f.topFolderId ?? null
  moveDocSubmitting.value = true
  try {
    const ok = await workspace.moveDocument(f.docId, folderId, f.categoryId)
    if (ok) showMoveDoc.value = false
  } finally {
    moveDocSubmitting.value = false
  }
}

// ==========================================
// 编辑文件夹
// ==========================================
function onEditFolder(f: MineruFolder) {
  editFolderForm.value = { id: f.id, name: f.name, categoryId: f.category_id }
  _editFolderOrig = { name: f.name, categoryId: f.category_id }
  showEditFolder.value = true
}

async function onSubmitEditFolder() {
  const f = editFolderForm.value
  if (!f.id) {
    notify.error('编辑异常：未选中文件夹，请关闭后重试', { category: 'workspace', code: 'workspace.form.no_folder_selected' })
    return
  }
  const name = f.name.trim()
  if (!name) {
    notify.warning('请填写文件夹名', { category: 'workspace', code: 'workspace.form.folder_name_required' })
    return
  }
  if (typeof f.categoryId !== 'number') {
    notify.warning('请选择目标知识库', { category: 'workspace', code: 'workspace.form.category_required' })
    return
  }
  editFolderSubmitting.value = true
  try {
    // 先改名后移动：改名失败（如 409 同名）则不移动；
    // 移动失败时改名已生效，提示用户修正后重试（弹窗不关）
    if (_editFolderOrig && name !== _editFolderOrig.name) {
      const ok = await workspace.renameFolder(f.id, name)
      if (!ok) return
      _editFolderOrig.name = name
    }
    if (_editFolderOrig && f.categoryId !== _editFolderOrig.categoryId) {
      const ok = await workspace.moveFolder(f.id, f.categoryId)
      if (!ok) {
        if (name !== _editFolderOrig.name) {
          notify.warning('名称已保存；移动未完成，请修正后重试', { category: 'workspace', code: 'workspace.folder.move_partial' })
        }
        return
      }
    }
    showEditFolder.value = false
  } finally {
    editFolderSubmitting.value = false
  }
}

// ==========================================
// 删除
// ==========================================
function onDeleteCategory(c: MineruCategory) {
  void workspace.deleteCategory(c.id, c.name)
}
function onDeleteFolder(f: MineruFolder) {
  void workspace.deleteFolder(f.id, f.name)
}
function onDeleteDoc(d: MineruDocument) {
  void workspace.deleteDocument(d.document_id, d.document_title)
}

// ==========================================
// 导出
// ==========================================
function onExportCategory(c: MineruCategory) {
  void workspace.exportCategory(c.id, c.name)
}
function onExportFolder(f: MineruFolder) {
  void workspace.exportFolder(f.id, f.name)
}
function onDownloadDoc(d: MineruDocument) {
  void workspace.downloadDocument(d.document_id)
}

// ==========================================
// 上传（input + 拖拽）
// ==========================================
async function onFileSelected(e: Event) {
  const target = e.target as HTMLInputElement
  if (!target.files || !target.files.length) return
  await uploadFiles(Array.from(target.files))
  target.value = ''
}

async function onDrop(e: DragEvent) {
  isDragOver.value = false
  if (!uploadAllowed.value) return
  if (!e.dataTransfer || !e.dataTransfer.files.length) return
  await uploadFiles(Array.from(e.dataTransfer.files))
}

async function uploadFiles(files: File[]) {
  for (const file of files) {
    const opts: { categoryId?: number; folderId?: number; visibility?: 'public' | 'private' } = {}
    // 虚拟「未分类」条目（'uncategorized'）下上传：不设 categoryId → 后端默认 category_id=NULL
    if (typeof workspace.currentCategoryId === 'number') opts.categoryId = workspace.currentCategoryId
    if (workspace.currentFolderId) opts.folderId = workspace.currentFolderId
    // 终态通知（成功/去重/失败）由后端 _run_ingest_task 广播统一推送（SSE 实时 + 60s 补漏），
    // 前端不再本地发——否则同事件产生两条落库通知（id 不同，_seenIds 去重拦不住）
    await workspace.uploadDocument(file, opts)
  }
  void workspace._refreshCurrentLayer()
}
</script>

<style scoped lang="scss">
// 工作空间面板：撑满 .ba-v3-main flex 容器（不再是 absolute overlay）
.ba-v3-workspace-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.ba-v3-workspace-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--ba-card-border);
}

.ba-v3-workspace-toolbar-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: var(--ba-card-text);
  font-weight: 500;
}

// 关闭按钮：静止态归浅朴素级（hover 红色调暗示「关闭」，danger 语义不随按钮组）
.ba-v3-workspace-close {
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  padding: 0;
  background: transparent;
  border: none;
  border-radius: 6px;
  color: var(--ba-button-plain-light-text, var(--ba-card-muted));
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background 0.15s, color 0.15s;

  svg {
    width: 14px;
    height: 14px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    background: var(--ba-danger-dim);
    color: var(--ba-accent-danger);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
  }
}

.ba-v3-workspace-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.ba-v3-workspace-actions {
  display: flex;
  gap: 8px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--ba-card-border);
}

.ba-v3-ws-btn {
  // 浅实心级：次级主操作（新建知识库/文件夹/上传文档）
  background: var(--ba-button-light-bg, rgba(59, 130, 246, 0.1));
  border: 1px solid var(--ba-button-light-border, rgba(59, 130, 246, 0.3));
  color: var(--ba-button-light-text, #ffffff);
  padding: 5px 12px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  transition: all 0.15s ease;

  &:hover {
    background: var(--ba-button-light-bg-hover, rgba(37, 99, 235, 0.3));
  }
}

.ba-v3-ws-upload {
  cursor: pointer;
}

.ba-v3-ws-hint {
  color: var(--ba-card-muted);
  font-size: 12px;
}

.ba-v3-workspace-list {
  flex: 1;
  overflow-y: auto;
  padding: 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 6px;

  &.ba-v3-drag-over {
    // 拖放指示非按钮：accent 派生，不随按钮组配置（glow/dim 派生已退役）
    background: color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 10%, transparent);
    outline: 2px dashed color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 30%, transparent);
    outline-offset: -8px;
  }
}

.ba-v3-ws-empty {
  text-align: center;
  color: var(--ba-card-muted);
  font-size: 13px;
  padding: 40px 20px;
}

// 键盘漫游高亮：复用 hover 视觉；卡片样式在子组件 scoped 内，须 :deep 穿透。
// 操作钮同步显出（鼠标靠 :hover，键盘靠 .is-roving-active）
.ba-v3-workspace-list :deep(.ba-v3-workspace-card.is-roving-active) {
  background: var(--ba-card-hover-bg);
  border-color: var(--ba-button-plain-border, var(--ba-card-border));

  .ba-v3-card-actions {
    opacity: 1;
  }
}

// 弹窗内 el-select 撑满表单项宽度
.ba-v3-move-select {
  width: 100%;
}

</style>

<!-- 全局样式（非 scoped）：el-select popper 默认 teleport 到 body（z-index 2000+），
     低于 .ba-v3-panel(z-index 99998) 会被面板完全遮挡；
     且本弹窗是 append-to-body 的 el-dialog，theme.scss 把 .el-overlay-dialog 提到 100001，
     popper 若只有 100000 会被 dialog 容器盖住（下拉看起来没有选项）——
     须抬到 100002（高于 overlay-dialog，与 .el-notification 同级） -->
<style lang="scss">
.ba-v3-move-popper {
  z-index: 100002 !important;
}
</style>
