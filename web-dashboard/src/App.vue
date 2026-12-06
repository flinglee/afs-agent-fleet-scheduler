<template>
  <div id="afs-app" :style="{ zoom: fontScale }">
    <div v-if="auth.token && !$route.meta.bare" class="shell">
      <!-- signature left rail -->
      <aside class="rail">
        <div class="rail-mark">
          <span class="rail-mark-glyph">A</span>
          <span class="rail-mark-ring"></span>
        </div>
        <div class="rail-rule"></div>
        <nav class="rail-nav">
          <router-link v-for="n in nav" :key="n.to" :to="n.to" class="rail-item"
                       :class="{ active: $route.path === n.to }" :title="n.label">
            <el-icon :size="19"><component :is="n.icon" /></el-icon>
            <span class="rail-tip">{{ n.label }}</span>
          </router-link>
        </nav>
        <div class="rail-foot">
          <span class="status-dot" :class="{ on: slots.connected }"></span>
        </div>
      </aside>

      <!-- main column -->
      <div class="main-col">
        <header class="topbar">
          <div class="topbar-id">
            <span class="topbar-title">AGENT FLEET SCHEDULER</span>
            <span class="topbar-ver mono">CTRL / BL1.0</span>
          </div>
          <div class="topbar-status">
            <span class="mono live-tag"><span class="status-dot on"></span> CONTROL PLANE · ONLINE</span>
            <div class="topbar-user">
              <span class="mono">{{ auth.user }}</span>
              <span class="role-pill" :class="auth.role">{{ auth.role === 'supervisor' ? 'SUPERVISOR' : 'WORKER' }}</span>
              <button class="font-toggle" @click="toggleFont" :title="'切换字号（当前 '+fontScale+'）'">{{ fontScale === 1 ? 'A⁺ 大字' : 'A 标准' }}</button>
              <button class="logout" @click="doLogout">退出</button>
            </div>
          </div>
        </header>
        <main class="workspace">
          <router-view />
        </main>
      </div>
    </div>
    <router-view v-else />
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Monitor, Folder, Plus, Checked, Cpu, Setting, DataAnalysis } from '@element-plus/icons-vue'
import { useAuthStore } from './stores/auth'
import { useSlotsStore } from './stores/slots'
const auth = useAuthStore()
const slots = useSlotsStore()
const router = useRouter()
// 字号缩放：老花眼/大屏可切 1.25 倍，存 localStorage 跨刷新保持
const fontScale = ref(Number(localStorage.getItem('afs-font-scale') || 1))
function toggleFont(){
  fontScale.value = fontScale.value === 1 ? 1.25 : 1
  localStorage.setItem('afs-font-scale', String(fontScale.value))
}
// 按干活流程排：说需求/拆解 → 派工 → 评审 → 看状态 → 项目 → 系统。
// 新手从上往下走一遍就是完整闭环；worker 只看到「工位总览」。
const navAll = [
  { key: 'dashboard', to: '/dashboard', label: '老板视图', icon: DataAnalysis },
  { key: 'plans', to: '/plans', label: '技术总体', icon: Cpu },
  { key: 'tasks', to: '/tasks/new', label: '派单', icon: Plus },
  { key: 'review', to: '/review', label: '评审', icon: Checked },
  { key: 'slots', to: '/slots', label: '工位总览', icon: Monitor },
  { key: 'projects', to: '/projects', label: '项目管理', icon: Folder },
  { key: 'manage', to: '/manage', label: '系统管理', icon: Setting },
]
// 角色镜头：只决定可见导航；写操作权限另由后端 require_supervisor 守门。
const nav = computed(() => navAll.filter(n => auth.navKeys.includes(n.key)))
function doLogout() { auth.logout(); router.push('/login') }
</script>

<style scoped>
.shell { display: flex; height: 100vh; overflow: hidden; }

/* left rail */
.rail {
  width: 68px; flex: 0 0 68px;
  background: var(--bg-deep);
  border-right: 1px solid var(--line);
  display: flex; flex-direction: column; align-items: center;
  padding: 18px 0 14px;
  z-index: 5;
}
.rail-mark { position: relative; width: 38px; height: 38px; display: grid; place-items: center; }
.rail-mark-glyph {
  font-family: var(--font-display); font-weight: 700; font-size: 22px; color: var(--bg-deep);
  background: var(--accent); width: 32px; height: 32px; display: grid; place-items: center;
  clip-path: polygon(0 0, 100% 0, 100% 78%, 78% 100%, 0 100%);
}
.rail-mark-ring { position: absolute; inset: -4px; border: 1px solid var(--accent-deep); transform: rotate(45deg); opacity: .5; }
.rail-rule { width: 1px; height: 22px; background: var(--line); margin: 18px 0 12px; }
.rail-nav { display: flex; flex-direction: column; gap: 8px; flex: 1; width: 100%; align-items: center; }
.rail-item {
  width: 44px; height: 44px; display: grid; place-items: center;
  color: var(--text-mute); text-decoration: none; border-radius: var(--radius);
  border: 1px solid transparent; position: relative; transition: all .18s ease;
}
.rail-item:hover { color: var(--text); background: var(--surface); }
.rail-item.active {
  color: var(--accent); background: var(--surface-2);
  border-color: var(--line); box-shadow: inset 3px 0 0 var(--accent);
}
.rail-tip {
  position: absolute; left: 52px; white-space: nowrap; background: var(--surface-3);
  border: 1px solid var(--line); color: var(--text); font-size: 12px; padding: 5px 9px;
  border-radius: var(--radius); opacity: 0; pointer-events: none; transition: opacity .15s; z-index: 20;
}
.rail-item:hover .rail-tip { opacity: 1; }
.rail-foot { padding-top: 10px; }

/* main */
.main-col { flex: 1; display: flex; flex-direction: column; min-width: 0; }
.topbar {
  height: 58px; flex: 0 0 58px; border-bottom: 1px solid var(--line);
  background: linear-gradient(180deg, var(--surface), var(--bg));
  display: flex; align-items: center; justify-content: space-between; padding: 0 24px;
}
.topbar-id { display: flex; align-items: baseline; gap: 14px; }
.topbar-title { font-family: var(--font-display); font-weight: 700; font-size: 15px; letter-spacing: 2px; }
.topbar-ver { font-size: 10px; color: var(--accent); letter-spacing: 1px; border: 1px solid var(--accent-deep); padding: 2px 6px; }
.topbar-status { display: flex; align-items: center; gap: 22px; }
.live-tag { font-size: 10px; color: var(--text-dim); letter-spacing: .8px; display: flex; align-items: center; gap: 7px; }
.status-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--text-mute); display: inline-block; }
.status-dot.on { background: var(--accent); box-shadow: 0 0 9px var(--accent); animation: pulse 2.4s ease-in-out infinite; }
@keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: .35; } }
.topbar-user { display: flex; align-items: center; gap: 10px; font-size: 12px; }
.role-pill { font-family: var(--font-data); font-size: 9px; letter-spacing: .8px; padding: 2px 7px; border: 1px solid var(--line); color: var(--text-dim); }
.role-pill.supervisor { color: var(--accent); border-color: var(--accent-deep); }
.font-toggle { background: transparent; border: 1px solid var(--line); color: var(--text-dim); cursor: pointer; font-family: var(--font-body); font-size: 11px; padding: 3px 8px; border-radius: var(--radius); }
.font-toggle:hover { color: var(--accent); border-color: var(--accent-deep); }
.logout { background: none; border: none; color: var(--text-mute); cursor: pointer; font-family: var(--font-body); font-size: 12px; }
.logout:hover { color: var(--danger); }
.workspace { flex: 1; overflow: auto; padding: 26px 30px 40px; }

/* login page: no rail — center it */
</style>
