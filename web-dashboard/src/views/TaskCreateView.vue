<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title"><span class="idx">03</span>派发任务</h1>
        <div class="page-sub">NEW DISPATCH / WORK PACKAGE</div>
      </div>
    </div>
    <div class="create-wrap">
      <div class="panel form-panel">
        <div class="panel-head"><span>DISPATCH PARAMETERS</span><span class="cap mono">MANUAL SOURCE</span></div>
        <div class="form-body">
          <div class="field"><label class="mono">// PROJECT</label>
            <el-select v-model="form.project" filterable placeholder="选择项目" style="width:100%">
              <el-option v-for="p in projects" :key="p.name" :label="p.name" :value="p.name" />
            </el-select>
          </div>
          <div class="row2">
            <div class="field"><label class="mono">// AGENT</label>
              <el-select v-model="form.agent_type" style="width:100%">
                <el-option v-for="a in agents" :key="a.agent_type" :label="a.label" :value="a.agent_type" />
              </el-select>
            </div>
            <div class="field"><label class="mono">// SLOT</label>
              <el-select v-model="form.slot_id" clearable placeholder="自动分配" style="width:100%">
                <el-option v-for="s in slots" :key="s.slot_id" :label="s.slot_id+' ('+s.runner_host+')'" :value="s.slot_id" />
              </el-select>
            </div>
          </div>
          <div class="field"><label class="mono">// INSTRUCTION</label>
            <el-input v-model="form.prompt" type="textarea" :rows="7" placeholder="描述这个工位要完成的工作…" />
          </div>
          <div class="row2">
            <div class="field"><label class="mono">// TIMEOUT (s)</label><el-input-number v-model="form.timeout" :min="60" :step="300" style="width:100%" /></div>
            <div class="field"><label class="mono">// FAN-OUT</label><el-input-number v-model="form.fanout" :min="1" :max="8" style="width:100%" /></div>
          </div>
          <div class="field"><label class="mono">// KIND</label>
            <el-radio-group v-model="form.kind">
              <el-radio value="biz">业务（进 AI 初审 + 人工终审，采纳即合并）</el-radio>
              <el-radio value="probe">探针（跑完自动 cancelled，不计指标）</el-radio>
            </el-radio-group>
          </div>
          <div class="field"><label class="mono">// ACCEPTANCE COMMANDS（可选，每行一条，由 Runner 完成后自动执行）</label>
            <el-input v-model="accCmdsText" type="textarea" :rows="2"
                      placeholder="python -m pytest -q&#10;npm run build" />
          </div>
          <div class="field"><label class="mono">// OUTPUTS（可选，每行一个文件；与在途任务冲突会被拒绝派工）</label>
            <el-input v-model="outputsText" type="textarea" :rows="2"
                      placeholder="backend/app/main.py&#10;frontend/src/App.vue" />
          </div>
          <div class="field"><label class="mono">// INPUTS（可选，每行一个文件；必须由前序任务产出或仓库已有）</label>
            <el-input v-model="inputsText" type="textarea" :rows="2"
                      placeholder="docs/design/plan-xxxx.md&#10;backend/app/models.py" />
          </div>
          <button class="submit-btn" :disabled="busy" @click="submit">
            <span>{{ busy ? 'DISPATCHING…' : 'DISPATCH TASK' }}</span><span class="arrow">→</span>
          </button>
        </div>
      </div>
      <aside class="panel hint-panel">
        <div class="panel-head"><span>DISPATCH NOTES</span></div>
        <div class="hint-body">
          <p><b class="mono">01 /</b> 任务提交后进入 <span class="mono accent">QUEUED</span>，由开发机 Runner 主动领取。</p>
          <p><b class="mono">02 /</b> Agent 在独立 worktree 执行，CLI 登录态留在开发机。</p>
          <p><b class="mono">03 /</b> 结果回传后进 <span class="mono amber">AI 初审</span>，通过后等人工终审。</p>
          <p><b class="mono">04 /</b> 采纳即把归档 diff 自动合并回执行机主仓并 commit。</p>
          <p><b class="mono">05 /</b> 业务任务绑定单一事实仓机器；探针可派任意机器，跑完自动 cancelled。</p>
        </div>
      </aside>
    </div>

    <div class="panel task-list" style="margin-top:18px">
      <div class="panel-head">
        <span>任务进度 / RECENT TASKS</span>
        <span class="mono cap">
          {{ activeCount }} 进行中 · {{ queuedCount }} 排队
          <button class="btn-ghost sm" @click="loadTasks">↻ REFRESH</button>
        </span>
      </div>
      <table class="ptable">
        <thead><tr><th>ID</th><th>STATE</th><th>AGENT</th><th>PROJECT</th><th>CLAIMED BY</th><th>INSTRUCTION</th></tr></thead>
        <tbody>
          <tr v-for="t in tasks" :key="t.id" @click="$router.push('/tasks/'+t.id)" class="clickable">
            <td class="mono tid">{{ t.id }}</td>
            <td><span class="mono st" :class="'s-'+t.state">{{ t.state }}</span></td>
            <td class="mono dim">{{ (t.agent_type||'—').toUpperCase() }}</td>
            <td class="mono dim">{{ t.project }}</td>
            <td class="mono dim">{{ t.claimed_by || '—' }}</td>
            <td class="instr">{{ (t.prompt||'').slice(0,60) }}</td>
          </tr>
          <tr v-if="!tasks.length"><td colspan="6" class="empty mono">暂无任务</td></tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api } from '../api'
const router = useRouter()
const projects = ref([]), agents = ref([]), slots = ref([]), busy = ref(false)
const tasks = ref([])
const activeCount = computed(() => tasks.value.filter(t => t.state==='running').length)
const queuedCount = computed(() => tasks.value.filter(t => t.state==='queued').length)
const form = ref({ project:'', agent_type:'qoder', slot_id:null, prompt:'', timeout:1800, fanout:1, kind:'biz' })
const accCmdsText = ref(''), outputsText = ref(''), inputsText = ref('')
async function loadTasks(){
  try {
    const all = await api.listTasks()
    tasks.value = all.filter(t => ['queued','running','review','review_ai','review_human','failed'].includes(t.state)).slice(0,25)
  } catch(e){ tasks.value = [] }
}
async function submit() {
  busy.value = true
  try {
    const acceptance_commands = accCmdsText.value.split('\n').map(s => s.trim())
      .filter(Boolean).map(s => s.split(/\s+/))
    const outputs = outputsText.value.split('\n').map(s => s.trim()).filter(Boolean)
    const inputs = inputsText.value.split('\n').map(s => s.trim()).filter(Boolean)
    const payload = { ...form.value }
    if (acceptance_commands.length) payload.acceptance_commands = acceptance_commands
    if (outputs.length) payload.outputs = outputs
    if (inputs.length) payload.inputs = inputs
    const created = await api.submitTask(payload)
    ElMessage.success('已提交 '+created.length+' 个任务'); await loadTasks()
  }
  finally { busy.value = false }
}
onMounted(async () => {
  [projects.value, agents.value, slots.value] = await Promise.all([api.listProjects(), api.listAgents(), api.listSlots()])
  loadTasks()
})
</script>
<style scoped>
.page-head { margin-bottom:22px; }
.create-wrap { display:grid; grid-template-columns: 1fr 300px; gap:18px; align-items:start; }
.form-body { padding:22px 24px; display:flex; flex-direction:column; gap:16px; }
.field { display:flex; flex-direction:column; gap:7px; }
.field label { font-size:10px; color:var(--text-mute); letter-spacing:1px; }
.row2 { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
.submit-btn { height:48px; background:var(--accent); color:var(--bg-deep); border:1px solid var(--accent); font-family:var(--font-display); font-weight:700; font-size:13px; letter-spacing:1.5px; cursor:pointer; display:flex; align-items:center; justify-content:space-between; padding:0 20px; border-radius:var(--radius); }
.submit-btn:hover:not(:disabled){ background:var(--accent-deep); color:var(--text); }
.submit-btn:disabled{ opacity:.6; cursor:wait; }
.arrow { font-size:18px; }
.hint-body { padding:18px 20px; display:flex; flex-direction:column; gap:16px; }
.hint-body p { margin:0; font-size:12px; line-height:1.7; color:var(--text-dim); }
.hint-body b { color:var(--text-mute); margin-right:6px; }
.accent { color:var(--accent); }.amber { color:var(--amber); }
.task-list .ptable { width:100%; border-collapse:collapse; font-size:12px; }
.task-list .ptable th { text-align:left; font-family:var(--font-data); font-size:10px; letter-spacing:1px; color:var(--text-mute); padding:10px 14px; border-bottom:1px solid var(--line); font-weight:500; }
.task-list .ptable td { padding:10px 14px; border-bottom:1px solid var(--line-soft); }
.task-list tr.clickable { cursor:pointer; }
.task-list tr.clickable:hover { background:var(--surface-2); }
.task-list .tid { color:var(--accent); font-size:11px; }
.task-list .instr { color:var(--text-dim); max-width:300px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.st { padding:3px 8px; border:1px solid var(--line); font-size:10px; }
.s-running { color:var(--accent); border-color:var(--accent); }
.s-queued { color:var(--text-dim); }
.s-failed { color:var(--danger); border-color:var(--danger); }
.s-review,.s-review_human,.s-review_ai { color:var(--amber); border-color:var(--amber); }
@media(max-width:900px){ .create-wrap{ grid-template-columns:1fr; } }
</style>
