<script setup lang="ts">
// 左侧导航：演示级纯前端高亮（无路由）；「情报知识库」提示经智能助手工作空间访问
import { ref } from 'vue'
import {
  Odometer,
  Aim,
  Location,
  Monitor,
  Bell,
  Collection,
  Setting,
} from '@element-plus/icons-vue'

const active = ref('situation')

const menus = [
  { key: 'situation', label: '态势总览', icon: Odometer },
  { key: 'targets', label: '目标管理', icon: Aim },
  { key: 'zones', label: '防区管理', icon: Location },
  { key: 'devices', label: '设备监控', icon: Monitor },
  { key: 'alerts', label: '告警中心', icon: Bell },
  { key: 'intel', label: '情报知识库', icon: Collection },
  { key: 'system', label: '系统设置', icon: Setting },
]
</script>

<template>
  <aside class="bcd-sidenav">
    <el-menu :default-active="active" class="bcd-menu" @select="(k: string) => (active = k)">
      <el-menu-item v-for="m in menus" :key="m.key" :index="m.key">
        <el-icon><component :is="m.icon" /></el-icon>
        <span>{{ m.label }}</span>
      </el-menu-item>
    </el-menu>

    <div class="bcd-sidenav-note">
      情报知识库与智能问答请点击右下角 <strong>智能助手</strong> 悬浮球
    </div>
  </aside>
</template>

<style scoped>
.bcd-sidenav {
  width: 200px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  background: var(--bcd-bg-1);
  border-right: 1px solid var(--bcd-border);
  padding-top: 8px;
}

/* el-menu 深蓝透明底定制 */
.bcd-menu {
  background: transparent;
  border-right: none;
  flex: 1;
}

.bcd-menu :deep(.el-menu-item) {
  color: var(--bcd-text-muted);
  height: 46px;
}

.bcd-menu :deep(.el-menu-item:hover) {
  background: var(--bcd-bg-2);
  color: var(--bcd-text);
}

.bcd-menu :deep(.el-menu-item.is-active) {
  background: linear-gradient(90deg, rgba(47, 123, 255, 0.25), transparent);
  border-right: 2px solid var(--bcd-accent);
  color: var(--bcd-cyan);
}

.bcd-sidenav-note {
  margin: 12px;
  padding: 10px;
  font-size: 11px;
  line-height: 1.6;
  color: var(--bcd-text-muted);
  border: 1px dashed var(--bcd-border);
  border-radius: 6px;
}

.bcd-sidenav-note strong {
  color: var(--bcd-cyan);
}
</style>
