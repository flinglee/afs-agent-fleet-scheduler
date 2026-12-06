<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title"><span class="idx">06</span>技术总体 · 目标</h1>
        <div class="page-sub">PLANNER / GOALS / 三级分工</div>
        <div class="page-hint">主流程：OP 里拆好 Epic → 点「执行 OP 已批准 Epic」整块并行派给 agent；仅在没有 Epic 时用「说需求」让 AI 拆。</div>
      </div>
      <div class="head-actions">
        <button class="btn-solid" :disabled="dispatching" @click="dispatchOpEpics" title="把 OpenProject 里已批准的 Epic 作为整块任务，直接并行派给各 agent（主流程）">{{ dispatching ? '导入中…' : '▶ 执行 OP 已批准 Epic' }}</button>
        <button class="btn-ghost" @click="dialog = true" title="仅用于还没有 Epic 的新需求：贴方案让 AI 拆解（会拆成小任务）">✦ 说需求 / 传方案</button>
      </div>
    </div>

    <div v-if="!goals.length" class="empty panel mono">
      NO GOALS YET — 下达一个目标，技术总体会拆成可派发任务（需你确认后才执行）。
    </div>
    <div class="goal-grid stagger">
      <div v-for="g in goals" :key="g.id" class="goal-card panel" @click="$router.push('/plans/' + g.id)">
        <div class="g-top">
          <span class="mono g-id">{{ g.id }}</span>
          <span class="g-top-right">
            <span class="mono g-state" :class="'s-' + g.state">{{ g.state }}</span>
            <button class="g-del" :disabled="g.state==='executing'" title="删除该计划及其任务"
                    @click.stop="delPlan(g)">DEL</button>
          </span>
        </div>
        <div class="g-title">{{ g.title }}</div>
        <div class="g-meta mono">
          <span>{{ g.summary?.items?.length || 0 }} TASKS</span>
          <span>{{ g.priority }}</span>
          <span>{{ fmt(g.created_at) }}</span>
        </div>
        <div class="g-arrow">→</div>
      </div>
    </div>

    <el-dialog v-model="dialog" title="说需求 / 传方案给技术总体" width="620px">
      <p class="tip mono">像跟我说话一样写：给谁用、要做什么、现在有什么、关键要求是什么。也可以直接把方案粘进来或上传文件——技术总体据此拆成任务，拆完你能逐条改/删，确认后才派工。</p>
      <el-form label-width="90px">
        <el-form-item label="目标标题"><el-input v-model="form.title" placeholder="例：订单系统升级可视化大屏" /></el-form-item>
        <el-form-item label="需求/方案">
          <el-input v-model="form.description" type="textarea" :rows="8" placeholder="把需求或方案贴进来，例如：&#10;运维主管要一个可视化大屏，实时展示机房资产/工位状态/分发任务/审计事件，支持按资产下钻、异常高亮，数据来自业务系统接口。" />
          <div class="upload-row">
            <label class="upload-btn">↑ 上传方案文件(.md/.txt)
              <input type="file" accept=".md,.txt,.markdown" @change="onFile" style="display:none" />
            </label>
            <span class="mono dim" v-if="fileName">{{ fileName }} · 已读入 {{ descLen }} 字</span>
            <span class="mono dim" v-else>或直接粘贴文字</span>
          </div>
        </el-form-item>
        <el-form-item label="调度项目">
          <el-select v-model="form.project" filterable allow-create default-first-option style="width:100%">
            <el-option v-for="p in projects" :key="p.name" :label="p.name" :value="p.name" />
          </el-select>
        </el-form-item>
        <el-form-item label="优先级">
          <el-select v-model="form.priority" style="width:100%">
            <el-option v-for="p in ['low','normal','high','urgent']" :key="p" :label="p" :value="p" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <button class="btn-ghost" @click="dialog=false">取消</button>
        <button class="btn-solid" :disabled="!form.title || busy" @click="submit">{{ busy ? '拆解中…' : '下达并拆解' }}</button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
const route = useRoute()
const goals = ref([]), projects = ref([]), dialog = ref(false), busy = ref(false), dispatching = ref(false)
const fileName = ref('')
const form = ref({ title:'', description:'', project:'default', priority:'normal' })
const descLen = computed(() => (form.value.description || '').length)
function fmt(t){ return t ? new Date(t).toLocaleString('zh-CN') : '—' }
async function load(){
  goals.value = await api.listPlans()
  try { projects.value = await api.listProjects() } catch(e){ projects.value = [] }
}
async function onFile(e){
  const f = e.target.files?.[0]; if(!f) return
  try {
    const text = await f.text(); fileName.value = f.name
    form.value.description = (form.value.description ? form.value.description + '\n\n' : '') + text
    if(!form.value.title) form.value.title = f.name.replace(/\.(md|txt|markdown)$/i,'')
    ElMessage.success(`已读入 ${f.name}`)
  } catch(err){ ElMessage.error('文件读取失败') }
}
async function submit(){
  busy.value = true
  try {
    await api.createGoal({ ...form.value })
    dialog.value = false; ElMessage.success('目标已拆解，请逐条审查后派工'); await load()
  } finally { busy.value = false }
}
async function dispatchOpEpics(){
  dispatching.value = true
  try {
    const r = await api.dispatchEpics()
    ElMessage.success(`已导入 ${r.created} 个 EPIC 为并行任务（跳过 ${r.skipped}）`)
    if (r.dispatched?.length) {
      ElMessageBox.alert(
        r.dispatched.map(d => `${d.epic} → ${(d.agent||'?').toUpperCase()} @ ${d.slot_id || '待分配'}`).join('<br/>'),
        '并行派发结果', { dangerouslyUseHTMLString: true })
    }
  } catch(e){ ElMessage.error('导入失败：' + (e.response?.data?.message || e.message)) }
  finally { dispatching.value = false }
}
async function delPlan(g){
  if (g.state === 'executing') { ElMessage.warning('执行中的计划不能删，请先终止'); return }
  await ElMessageBox.confirm(
    `删除计划 ${g.id}「${g.title}」及其 ${g.summary?.items?.length || 0} 条任务？此操作不可恢复。`,
    'DELETE PLAN', { type:'warning' })
  try {
    if (g.state === 'draft') await api.abortPlan(g.id, '删除前终止')
    await api.deletePlan(g.id)
    ElMessage.success('已删除'); await load()
  } catch(e){ ElMessage.error('删除失败：' + (e.response?.data?.message || e.message)) }
}
onMounted(() => {
  load()
  if (route.query.open === '1') dialog.value = true
})
</script>
<style scoped>
.page-head{display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:22px}
.head-actions{display:flex;align-items:center;gap:6px}
.page-hint{font-size:11px;color:var(--text-mute);margin-top:6px;max-width:680px;line-height:1.5}
.btn-solid{background:var(--accent);border:1px solid var(--accent);color:var(--bg-deep);font-family:var(--font-display);font-weight:700;font-size:12px;padding:9px 16px;cursor:pointer;border-radius:var(--radius)}
.btn-ghost{background:transparent;border:1px solid var(--line);color:var(--text-dim);font-family:var(--font-data);font-size:11px;padding:8px 12px;cursor:pointer;border-radius:var(--radius);margin-right:8px}
.goal-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px}
.goal-card{padding:18px;cursor:pointer;transition:transform .18s,border-color .18s}
.goal-card:hover{transform:translateY(-2px);border-color:var(--accent-deep)}
.g-top{display:flex;justify-content:space-between;align-items:center}
.g-top-right{display:flex;align-items:center;gap:10px}
.g-del{background:none;border:1px solid transparent;color:var(--danger);font-family:var(--font-data);font-size:10px;font-weight:600;letter-spacing:.6px;cursor:pointer;padding:3px 6px}
.g-del:hover:not(:disabled){border-color:var(--danger)}
.g-del:disabled{color:var(--text-mute);cursor:not-allowed}
.g-id{font-size:11px;color:var(--accent)}
.g-state{font-size:9px;padding:2px 7px;border:1px solid var(--line);color:var(--text-dim)}
.g-title{font-family:var(--font-display);font-size:17px;font-weight:600;margin:14px 0;color:var(--text)}
.g-meta{display:flex;gap:14px;font-size:9px;color:var(--text-mute);letter-spacing:.6px}
.g-arrow{position:absolute;right:16px;bottom:14px;color:var(--accent);font-size:18px}
.empty{padding:50px;text-align:center;color:var(--text-mute);font-size:12px}
.tip{font-size:11px;line-height:1.7;color:var(--text-dim);background:var(--surface-2);border:1px solid var(--line);padding:10px 12px;margin:0 0 14px}
.upload-row{display:flex;align-items:center;gap:12px;margin-top:8px}
.upload-btn{font-family:var(--font-data);font-size:10px;color:var(--accent);border:1px solid var(--line);padding:5px 10px;cursor:pointer}
.upload-btn:hover{border-color:var(--accent)}
</style>
