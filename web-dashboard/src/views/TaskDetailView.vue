<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title"><span class="idx">04</span>任务详情</h1>
        <div class="page-sub mono">{{ id }}</div>
      </div>
      <div v-if="auth.role==='supervisor' && task && ['queued','running'].includes(task.state)" class="head-btns">
        <button class="btn-steer" @click="steer">✎ 追加指令</button>
        <button class="btn-danger" @click="cancel">取消任务</button>
      </div>
    </div>

    <div v-if="task" class="detail-grid">
      <div class="panel">
        <div class="panel-head"><span>TELEMETRY</span><span class="cap mono">TASK RECORD</span></div>
        <div class="kv">
          <div class="kv-row"><span class="k mono">STATE</span><span class="v mono" :class="'s-'+task.state">{{ stateLabel(task.state) }}</span></div>
          <div class="kv-row"><span class="k mono">PROJECT</span><span class="v mono">{{ task.project }}</span></div>
          <div class="kv-row"><span class="k mono">AGENT</span><span class="v mono">{{ task.agent_type }}</span></div>
          <div class="kv-row"><span class="k mono">SLOT</span><span class="v mono">{{ task.slot_id || 'AUTO' }}</span></div>
          <div class="kv-row"><span class="k mono">ATTEMPT</span><span class="v mono accent">#{{ task.attempt }}</span></div>
          <div class="kv-row"><span class="k mono">EXIT</span><span class="v mono">{{ task.exit_code ?? '—' }}</span></div>
          <div class="kv-row"><span class="k mono">CREATED</span><span class="v mono dimcell">{{ fmt(task.created_at) }}</span></div>
        </div>
      </div>
      <div class="panel">
        <div class="panel-head"><span>INSTRUCTION</span></div>
        <pre class="instruction">{{ task.prompt }}</pre>
      </div>
    </div>

    <div class="panel log-panel">
      <div class="panel-head"><span>EXECUTION LOG</span><button class="btn-ghost sm" @click="loadLogs">↻ REFRESH</button></div>
      <pre class="log mono">{{ logs.stdout || '// no stdout captured' }}</pre>
      <pre v-if="logs.stderr" class="log err mono">{{ logs.stderr }}</pre>
    </div>
  </div>
</template>
<script setup>
import { ref, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useAuthStore } from '../stores/auth'
import { api } from '../api'
const route = useRoute(); const id = route.params.id; const auth = useAuthStore()
const task = ref(null); const logs = ref({ stdout:'', stderr:'' })
function stateLabel(s){ return ({queued:'QUEUED',running:'RUNNING',review:'REVIEW',accepted:'ACCEPTED',rejected:'REJECTED',failed:'FAILED',cancelled:'CANCELLED'})[s] || s?.toUpperCase() }
function fmt(t){ return t ? new Date(t).toLocaleString('zh-CN') : '—' }
async function load(){ task.value = await api.getTask(id) }
async function loadLogs(){ logs.value = await api.taskLogs(id) }
async function cancel(){ await api.cancelTask(id); ElMessage.success('已取消'); load() }
async function steer(){
  const { value } = await ElMessageBox.prompt(
    '补充指令会追加到原任务；运行中的任务会先取消再重跑（旧进程尽力强杀）。',
    '中途干预', { inputType: 'textarea', confirmButtonText: '确认', cancelButtonText: '取消' })
  if (!value || !value.trim()) return
  const r = await api.steerTask(id, value.trim())
  ElMessage.success(r.action === 'requeued' ? `已重排：${r.new_task_id}` : '指令已追加')
  load()
}
onMounted(() => { load(); loadLogs() })
</script>
<style scoped>
.page-head { display:flex; justify-content:space-between; align-items:flex-end; margin-bottom:22px; }
.head-btns { display:flex; gap:10px; align-items:center; }
.btn-danger { background:transparent; border:1px solid var(--danger); color:var(--danger); font-family:var(--font-data); font-size:11px; padding:8px 14px; cursor:pointer; border-radius:var(--radius); }
.btn-steer { background:transparent; border:1px solid var(--accent-deep); color:var(--accent); font-family:var(--font-data); font-size:11px; padding:8px 14px; cursor:pointer; border-radius:var(--radius); }
.btn-steer:hover { background:var(--surface-2); }
.detail-grid { display:grid; grid-template-columns: 1fr 1.3fr; gap:18px; margin-bottom:18px; }
.kv { padding:8px 18px; }
.kv-row { display:flex; justify-content:space-between; padding:11px 0; border-bottom:1px solid var(--line-soft); }
.kv-row:last-child { border:none; }
.k { font-size:10px; color:var(--text-mute); letter-spacing:1px; }
.v { font-size:12px; color:var(--text); }
.v.accent { color:var(--accent); }.v.dimcell { color:var(--text-dim); }
.s-running,.s-review { color:var(--accent); }.s-failed { color:var(--danger); }
.instruction { padding:18px 20px; margin:0; white-space:pre-wrap; font-size:13px; line-height:1.7; color:var(--text-dim); min-height:180px; }
.log-panel { margin-bottom:10px; }
.btn-ghost.sm { background:transparent; border:1px solid var(--line); color:var(--text-dim); font-family:var(--font-data); font-size:10px; padding:5px 9px; cursor:pointer; }
.log { margin:0; padding:16px 18px; max-height:300px; overflow:auto; font-size:11px; line-height:1.6; color:var(--text-dim); background:var(--bg-deep); }
.log.err { color:var(--danger); border-top:1px solid var(--line); }
@media(max-width:900px){ .detail-grid{ grid-template-columns:1fr; } }
</style>
