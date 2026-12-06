<template>
  <div>
    <div class="page-head stagger">
      <div>
        <h1 class="page-title"><span class="idx">05</span>系统管理</h1>
        <div class="page-sub">MANAGEMENT / CRUD CONSOLE</div>
      </div>
      <div class="head-actions">
        <span class="mono stat">RUNNERS {{ runners.length }} · ONLINE {{ onlineCount }}</span>
        <button class="btn-ghost" @click="loadAll">↻ REFRESH</button>
        <button class="btn-ghost danger" @click="purge" :disabled="!runners.length">PURGE OFFLINE</button>
      </div>
    </div>

    <!-- RUNNERS -->
    <section class="panel stagger">
      <div class="panel-head"><h2>RUNNERS / 执行代理</h2><span class="mono dim">{{ runners.length }} REGISTERED</span></div>
      <table class="mono tbl">
        <thead><tr><th>RUNNER ID</th><th>LABEL</th><th>HOST</th><th>STATE</th><th>LAST SEEN</th><th>ACTIONS</th></tr></thead>
        <tbody>
          <tr v-for="r in runners" :key="r.runner_id">
            <td>{{ r.runner_id }}</td>
            <td>{{ r.label }}</td>
            <td>{{ r.hostname }}</td>
            <td><span class="chip" :class="r.state">{{ r.state }}</span></td>
            <td>{{ fmt(r.last_seen) }}</td>
            <td class="acts">
              <button @click="renameRunner(r)">RENAME</button>
              <button v-if="!r.revoked" @click="apiCall(api.revokeRunner(r.runner_id),'已停用')">REVOKE</button>
              <button v-else @click="apiCall(api.restoreRunner(r.runner_id),'已恢复')">RESTORE</button>
              <button class="danger" @click="delRunner(r)">DELETE</button>
            </td>
          </tr>
          <tr v-if="!runners.length"><td colspan="6" class="empty">NO RUNNERS</td></tr>
        </tbody>
      </table>
    </section>

    <!-- PROJECTS -->
    <section class="panel stagger">
      <div class="panel-head"><h2>PROJECTS / 调度项目</h2><span class="mono dim">{{ projects.length }} REGISTERED</span></div>
      <table class="mono tbl">
        <thead><tr><th>PROJECT</th><th>LABEL</th><th>ROOT</th><th>BRANCH</th><th>ACTIONS</th></tr></thead>
        <tbody>
          <tr v-for="p in projects" :key="p.name">
            <td>{{ p.name }}</td><td>{{ p.label || p.name }}</td>
            <td class="trunc">{{ p.root_path }}</td><td>{{ p.branch }}</td>
            <td class="acts">
              <button @click="renameProject(p)">RENAME</button>
              <button class="danger" @click="delProject(p)">DELETE</button>
            </td>
          </tr>
          <tr v-if="!projects.length"><td colspan="5" class="empty">NO PROJECTS</td></tr>
        </tbody>
      </table>
    </section>

    <!-- COMMAND ALLOWLIST -->
    <section class="panel stagger">
      <div class="panel-head"><h2>TEST COMMAND POLICY / 测试命令白名单</h2><span class="mono dim">本机 Runner 8050 门禁</span></div>
      <div style="padding:14px 18px">
        <div class="mono dim" style="margin-bottom:8px">agent 只能执行下列测试命令（argv 前缀匹配，禁止 shell 注入）；未列命令会被拒绝。</div>
        <div v-if="cmdPolicy" class="mono" style="display:flex;flex-wrap:wrap;gap:8px">
          <span v-for="c in cmdPolicy.allow" :key="c" class="chip">{{ c }}</span>
          <span class="dim">TIMEOUT {{ cmdPolicy.timeout_seconds }}s · {{ cmdPolicy.enabled ? 'ENABLED' : 'DISABLED' }}</span>
        </div>
        <div v-else class="mono dim">本机 Runner 未在线（8050 不可达），无法读取白名单。</div>
      </div>
    </section>

    <!-- PLANS -->
    <section class="panel stagger">
      <div class="panel-head"><h2>PLANS / 目标拆解</h2><span class="mono dim">{{ plans.length }} PLANS</span></div>
      <table class="mono tbl">
        <thead><tr><th>PLAN ID</th><th>TITLE</th><th>STATE</th><th>ACTIONS</th></tr></thead>
        <tbody>
          <tr v-for="p in plans" :key="p.id">
            <td>{{ p.id }}</td><td class="trunc">{{ p.title }}</td><td><span class="chip" :class="p.state">{{ p.state }}</span></td>
            <td class="acts"><button class="danger" @click="delPlan(p)">DELETE</button></td>
          </tr>
          <tr v-if="!plans.length"><td colspan="4" class="empty">NO PLANS</td></tr>
        </tbody>
      </table>
    </section>

    <!-- TASKS (终态可删) -->
    <section class="panel stagger">
      <div class="panel-head"><h2>TASKS / 终态任务清理</h2><span class="mono dim">{{ deletableTasks.length }} DELETABLE</span></div>
      <table class="mono tbl">
        <thead><tr><th>TASK ID</th><th>PROJECT</th><th>STATE</th><th>CLAIMED BY</th><th>ACTIONS</th></tr></thead>
        <tbody>
          <tr v-for="t in deletableTasks.slice(0,30)" :key="t.id">
            <td>{{ t.id }}</td><td>{{ t.project }}</td><td><span class="chip" :class="t.state">{{ t.state }}</span></td>
            <td>{{ t.claimed_by || '-' }}</td>
            <td class="acts"><button class="danger" @click="delTask(t)">DELETE</button></td>
          </tr>
          <tr v-if="!deletableTasks.length"><td colspan="5" class="empty">NO TERMINAL TASKS</td></tr>
        </tbody>
      </table>
    </section>
  </div>
</template>
<script setup>
import { computed, ref, onMounted } from 'vue'
import { ElMessageBox, ElMessage } from 'element-plus'
import { api, localAgent } from '../api'

const runners = ref([]), projects = ref([]), plans = ref([]), tasks = ref([])
const cmdPolicy = ref(null)
const onlineCount = computed(() => runners.value.filter(r => r.state === 'online').length)
const deletableTasks = computed(() => tasks.value.filter(t =>
  ['cancelled','failed','rejected','accepted'].includes(t.state)))

function fmt(s){ return s ? new Date(s).toLocaleString('zh-CN',{hour12:false}) : '—' }
async function apiCall(p, msg){ try { await p; ElMessage.success(msg); loadAll() } catch(e){ ElMessage.error(e.response?.data?.message || '操作失败') } }
async function loadAll(){
  const [rs,ps,pl,ts] = await Promise.all([
    api.listRunners(), api.listProjects(), api.listPlans(), api.listTasks({ limit: 200 })
  ])
  runners.value = rs; projects.value = ps; plans.value = pl
  tasks.value = ts
  try { cmdPolicy.value = await localAgent.get('/commands/allowlist') } catch(e){ cmdPolicy.value = null }
}
async function renameRunner(r){
  const { value } = await ElMessageBox.prompt('新显示名','RENAME RUNNER',{ inputValue:r.label })
  if (value) await apiCall(api.renameRunner(r.runner_id, value),'已改名')
}
async function delRunner(r){
  await ElMessageBox.confirm(`删除 runner ${r.runner_id}？`,'DELETE',{type:'warning'})
  await apiCall(api.deleteRunner(r.runner_id),'已删除')
}
async function renameProject(p){
  const { value } = await ElMessageBox.prompt('新显示名','RENAME PROJECT',{ inputValue:p.label || p.name })
  if (value) await apiCall(api.updateProject(p.name, { label:value }),'已改名')
}
async function delProject(p){
  await ElMessageBox.confirm(`删除项目 ${p.name}？（有活跃任务则拒绝）`,'DELETE',{type:'warning'})
  await apiCall(api.deleteProject(p.name),'已删除')
}
async function delPlan(p){
  await ElMessageBox.confirm(`删除计划 ${p.id} 及其任务？（活跃任务先 abort）`,'DELETE',{type:'warning'})
  await apiCall(api.deletePlan(p.id),'已删除')
}
async function delTask(t){ await apiCall(api.deleteTask(t.id),'已删除') }
async function purge(){
  await ElMessageBox.confirm('清理所有离线超过 5 分钟且无活跃任务的 runner？','PURGE',{type:'warning'})
  await apiCall(api.purgeRunners(5),'已清理')
}
onMounted(loadAll)
</script>
<style scoped>
.page-head { display:flex; align-items:flex-end; justify-content:space-between; margin-bottom:22px; }
.head-actions { display:flex; align-items:center; gap:12px; }
.stat { font-size:10px; color:var(--accent); letter-spacing:.8px; }
.btn-ghost { background:transparent; border:1px solid var(--line); color:var(--text-dim); font-family:var(--font-data); font-size:11px; padding:8px 12px; cursor:pointer; border-radius:var(--radius); }
.btn-ghost:hover { border-color:var(--accent); color:var(--accent); }
.btn-ghost.danger { color:var(--danger); border-color:var(--danger); }
.panel { background:var(--surface); border:1px solid var(--line); margin-bottom:18px; }
.panel-head { display:flex; justify-content:space-between; align-items:center; padding:12px 16px; border-bottom:1px solid var(--line); }
.panel-head h2 { font-family:var(--font-display); font-size:13px; letter-spacing:1px; margin:0; }
.dim { color:var(--text-mute); font-size:9px; letter-spacing:1px; }
.tbl { width:100%; border-collapse:collapse; font-size:11px; }
.tbl th { text-align:left; padding:9px 14px; color:var(--text-mute); font-size:9px; letter-spacing:1px; border-bottom:1px solid var(--line); }
.tbl td { padding:9px 14px; border-bottom:1px solid var(--line); color:var(--text-dim); }
.tbl tr:last-child td { border-bottom:none; }
.trunc { max-width:320px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.chip { display:inline-block; padding:2px 7px; border:1px solid var(--line); font-size:9px; letter-spacing:.5px; }
.chip.online { color:var(--accent); border-color:var(--accent-deep); }
.chip.revoked,.chip.failed,.chip.rejected { color:var(--danger); border-color:var(--danger); }
.chip.review,.chip.review_ai,.chip.review_human { color:var(--amber); border-color:var(--amber); }
.chip.accepted { color:var(--blue); }
.acts { white-space:nowrap; }
.acts button { background:none; border:none; color:var(--text-dim); font-family:var(--font-data); font-size:9px; cursor:pointer; letter-spacing:.5px; padding:2px 5px; }
.acts button:hover { color:var(--accent); }
.acts button.danger { color:var(--danger); }
.empty { text-align:center; color:var(--text-mute); padding:20px; }
</style>
