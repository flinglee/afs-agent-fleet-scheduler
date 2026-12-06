<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title"><span class="idx">07</span>计划详情</h1>
        <div class="page-sub mono">{{ id }}</div>
      </div>
      <div class="head-actions">
        <button class="btn-ghost" @click="summarize">↻ 汇总</button>
        <button v-if="plan.state === 'draft'" class="btn-solid" @click="doDispatch">✓ 批准并派工</button>
        <button v-if="canDecomposeCode" class="btn-solid" @click="doDecomposeCode">✦ 基于设计拆编码</button>
        <button v-if="!['done','aborted'].includes(plan.state)" class="btn-danger" @click="doAbort">终止计划</button>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head"><span>{{ plan.title || 'LOADING…' }}</span><span class="cap mono">{{ plan.state }}</span></div>
      <div class="sum-strip mono" v-if="summary">
        <span>PROGRESS <b>{{ summary.progress }}%</b></span>
        <span>TOTAL <b>{{ summary.total }}</b></span>
        <span v-for="(n,s) in summary.by_state" :key="s">{{ s.toUpperCase() }} <b>{{ n }}</b></span>
      </div>
      <div class="gate-strip mono" v-if="plan.design_task_id">
        <span>DESIGN GATE</span>
        <b :class="plan.design_approved ? 'gate-ok' : 'gate-lock'">
          {{ plan.design_approved ? 'APPROVED' : 'LOCKED（设计未批准）' }}
        </b>
        <span class="dim">design_task={{ plan.design_task_id }}</span>
      </div>
      <div v-if="dagChains.length" class="dag-strip">
        <div class="dag-title mono">// 依赖链（DAG）</div>
        <div v-for="(chain,i) in dagChains" :key="i" class="dag-chain mono">
          <template v-for="(node,j) in chain" :key="node.id">
            <span class="dag-node" :class="'s-'+node.state" :title="node.id">{{ node.label }}</span>
            <span v-if="j < chain.length-1" class="dag-arrow">→</span>
          </template>
        </div>
      </div>
      <p v-if="plan.state==='draft'" class="review-tip mono">这是待批准的拆解结果。点 EDIT 逐条改 prompt/验收/agent，不合理的直接 DEL——确认无误后再点「批准并派工」。</p>
      <p v-if="plan.state==='designing' && !plan.design_approved" class="review-tip mono">设计冻结：先派「设计」任务产出 docs/design/*.md；在评审页采纳设计后自动拆编码任务。</p>
      <table class="ptable">
        <thead><tr><th>ID</th><th>PHASE</th><th>STATE</th><th>AGENT</th><th>CAPS</th><th>PROMPT / ACCEPTANCE</th><th>OUTPUTS</th><th>AI REVIEW</th><th></th></tr></thead>
        <tbody>
          <tr v-for="t in plan.tasks" :key="t.id">
            <td class="mono tid" @click="$router.push('/tasks/'+t.id)">{{ t.id }}</td>
            <td class="mono dim">{{ (t.phase || 'code').toUpperCase() }}</td>
            <td><span class="mono st" :class="'s-'+t.state">{{ t.state }}</span></td>
            <td class="mono dim">{{ (t.agent_type||'—').toUpperCase() }}</td>
            <td class="mono dim">{{ t.capability || '—' }}</td>
            <td class="dim">
              <div class="cell-prompt">{{ t.prompt || '—' }}</div>
              <div class="cell-accept">验收: {{ t.acceptance || '—' }}</div>
              <div v-if="t.parent_task_id" class="cell-accept">依赖: {{ t.parent_task_id }}</div>
            </td>
            <td class="mono dim outputs-cell">{{ (t.outputs || []).join('\n') || '—' }}</td>
            <td class="mono dim">{{ aiLabel(t) }}</td>
            <td class="acts">
              <button v-if="t.state === 'review_ai'" class="btn-ghost sm" @click="runReview(t.id)">AI 初审</button>
              <template v-if="plan.state==='draft' && t.state==='planned'">
                <button class="btn-ghost sm" @click="openEdit(t)">EDIT</button>
                <button class="btn-ghost sm danger" @click="delTask(t)">DEL</button>
              </template>
            </td>
          </tr>
          <tr v-if="!plan.tasks?.length"><td colspan="9" class="empty mono">NO TASKS</td></tr>
        </tbody>
      </table>
    </div>

    <el-dialog v-model="editDlg" title="修正拆解结果 / 不盲信 LLM" width="640px">
      <el-form label-width="80px">
        <el-form-item label="Prompt"><el-input v-model="editForm.prompt" type="textarea" :rows="5" /></el-form-item>
        <el-form-item label="验收标准"><el-input v-model="editForm.acceptance" type="textarea" :rows="3" /></el-form-item>
        <el-form-item label="Agent">
          <el-select v-model="editForm.agent_type" style="width:100%">
            <el-option v-for="a in ['qoder','qwen_code','codebuddy','doubao_api']" :key="a" :label="a" :value="a" />
          </el-select>
        </el-form-item>
        <el-form-item label="能力">
          <el-select v-model="editForm.capability" style="width:100%">
            <el-option v-for="c in ['code','test','doc','ops']" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <button class="btn-ghost" @click="editDlg=false">取消</button>
        <button class="btn-solid" @click="saveEdit">保存</button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessageBox, ElMessage } from 'element-plus'
import { api } from '../api'
const id = useRoute().params.id
const plan = ref({ tasks: [], state: '' }), summary = ref(null)
const editDlg = ref(false), editTaskId = ref('')
const editForm = ref({ prompt:'', acceptance:'', agent_type:'qoder', capability:'code' })
// P1-1：设计已采纳合入但尚未拆编码时，显示「基于设计拆编码」按钮
const canDecomposeCode = computed(() => {
  if (!plan.value.design_task_id || plan.value.design_approved) return false
  const d = (plan.value.tasks || []).find(t => t.id === plan.value.design_task_id)
  return d && d.state === 'accepted'
})
// P1-5：把 parent_task_id 链展开成可视化 DAG（每根链一行）
const dagChains = computed(() => {
  const tasks = plan.value.tasks || []
  if (tasks.length < 2) return []
  const byParent = {}
  tasks.forEach(t => { if (t.parent_task_id) (byParent[t.parent_task_id] = byParent[t.parent_task_id] || []).push(t) })
  const roots = tasks.filter(t => !t.parent_task_id || !tasks.some(x => x.id === t.parent_task_id))
  const chains = []
  const walk = (node, cur) => {
    const next = [node, ...cur]
    const kids = byParent[node.id] || []
    if (!kids.length) { chains.push(next); return }
    kids.forEach(k => walk(k, next))
  }
  roots.forEach(r => walk(r, []))
  return chains.map(chain => chain.map(n => ({ id: n.id, state: n.state, label: (n.phase === 'design' ? '◆ ' : '') + n.id.slice(-6) })))
})
function aiLabel(t){
  const r = t.ai_review
  if (r && r.verdict) return `${r.verdict.toUpperCase()}${r.risk_level ? ' / '+r.risk_level.toUpperCase() : ''}`
  return t.state === 'review_human' ? 'PASS → HUMAN' : '—'
}
function openEdit(t){
  editTaskId.value = t.id
  editForm.value = { prompt:t.prompt||'', acceptance:t.acceptance||'',
                     agent_type:t.agent_type||'qoder', capability:t.capability||'code' }
  editDlg.value = true
}
async function saveEdit(){
  await api.updatePlanTask(id, editTaskId.value, { ...editForm.value })
  editDlg.value = false; ElMessage.success('已修正'); await load()
}
async function delTask(t){
  await ElMessageBox.confirm(`删掉这条任务？${t.id}`,'DELETE',{type:'warning'})
  await api.deletePlanTask(id, t.id); ElMessage.success('已删除'); await load()
}
async function load(){ plan.value = await api.getPlan(id) }
async function summarize(){ summary.value = await api.planSummary(id) }
async function doDispatch(){
  await ElMessageBox.confirm('确认按拆解结果派工？任务将进入执行队列。','DISPATCH',{type:'warning'})
  const r = await api.dispatchPlan(id); ElMessage.success(`已派工 ${r.submitted.length} 条`); await load()
}
async function doDecomposeCode(){
  try {
    const r = await api.decomposeCode(id)
    ElMessage.success(`已基于设计拆出 ${r.created.length} 条编码任务`)
  } catch(e) { ElMessage.error('拆解失败：' + (e.response?.data?.message || e.message)) }
  await load()
}
async function doAbort(){
  await ElMessageBox.confirm('终止该计划及其未完成任务？','ABORT',{type:'warning'})
  await api.abortPlan(id, '人工终止'); ElMessage.success('已终止'); await load()
}
async function runReview(tid){ await api.runAiReview(tid); ElMessage.success('AI 初审完成'); await load() }
onMounted(() => { load(); summarize() })
</script>
<style scoped>
.page-head{display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:22px}
.head-actions{display:flex;gap:10px}
.btn-solid{background:var(--accent);border:1px solid var(--accent);color:var(--bg-deep);font-weight:700;font-size:12px;padding:9px 16px;cursor:pointer;border-radius:var(--radius)}
.btn-ghost{background:transparent;border:1px solid var(--line);color:var(--text-dim);font-family:var(--font-data);font-size:11px;padding:8px 12px;cursor:pointer;border-radius:var(--radius)}
.btn-ghost.sm{padding:4px 8px;font-size:10px}
.btn-danger{background:transparent;border:1px solid var(--danger);color:var(--danger);font-size:11px;padding:9px 14px;cursor:pointer;border-radius:var(--radius)}
.sum-strip{display:flex;gap:26px;padding:14px 18px;border-bottom:1px solid var(--line);font-size:10px;color:var(--text-mute);letter-spacing:.8px}
.sum-strip b{color:var(--accent);font-size:14px;margin-left:6px}
.ptable{width:100%;border-collapse:collapse;font-size:12px}
.ptable th{text-align:left;font-family:var(--font-data);font-size:10px;letter-spacing:1px;color:var(--text-mute);padding:12px 16px;border-bottom:1px solid var(--line);font-weight:500}
.ptable td{padding:13px 16px;border-bottom:1px solid var(--line-soft)}
.ptable tbody tr:hover{background:var(--surface-2)}
.tid{color:var(--accent);cursor:pointer}
.st{font-size:9px;padding:2px 7px;border:1px solid var(--line)}
.s-planned,.s-review_ai{color:var(--amber)}.s-review_human{color:var(--accent)}.s-accepted{color:var(--blue)}
.dim{color:var(--text-dim)}
.empty{text-align:center;color:var(--text-mute);padding:40px}
.review-tip{font-size:11px;line-height:1.6;color:var(--amber);background:var(--surface-2);border-left:2px solid var(--amber);padding:9px 12px;margin:14px 0}
.cell-prompt{color:var(--text);max-width:380px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cell-accept{font-size:10px;color:var(--text-mute);margin-top:3px;max-width:380px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.acts{white-space:nowrap}
.btn-ghost.sm.danger{color:var(--danger);border-color:var(--danger)}
.gate-strip{display:flex;gap:18px;align-items:center;padding:10px 18px;border-bottom:1px solid var(--line);font-size:10px;letter-spacing:.8px;color:var(--text-mute)}
.gate-strip b{font-size:11px}
.gate-ok{color:var(--accent)}
.gate-lock{color:var(--amber)}
.dag-strip{padding:12px 18px;border-bottom:1px solid var(--line-soft);background:var(--surface-2)}
.dag-title{font-size:10px;color:var(--accent);letter-spacing:1px;margin-bottom:8px}
.dag-chain{font-size:11px;color:var(--text-dim);padding:3px 0;white-space:nowrap;overflow-x:auto}
.dag-node{border:1px solid var(--line);padding:2px 7px;border-radius:2px}
.dag-node.s-accepted{color:var(--accent);border-color:var(--accent)}
.dag-node.s-failed{color:var(--danger);border-color:var(--danger)}
.dag-node.s-review_ai,.dag-node.s-planned{color:var(--amber);border-color:var(--amber)}
.dag-arrow{color:var(--text-mute);margin:0 5px}
.outputs-cell{white-space:pre-wrap;font-size:10px;max-width:180px}
</style>
