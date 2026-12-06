<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title"><span class="idx">05</span>评审队列</h1>
        <div class="page-sub">REVIEW BENCH / {{ list.length }} PENDING</div>
      </div>
    </div>
    <div class="review-grid">
      <div class="panel queue">
        <div class="panel-head">
          <span class="tabs">
            <button :class="{on:tab==='pending'}" @click="tab='pending';current=null;fanoutDetail=null">PENDING</button>
            <button :class="{on:tab==='history'}" @click="tab='history';current=null;fanoutDetail=null;loadHistory()">HISTORY</button>
            <button :class="{on:tab==='probes'}" @click="tab='probes';current=null;fanoutDetail=null;loadProbes()">PROBES</button>
            <button :class="{on:tab==='fanout'}" @click="tab='fanout';current=null;loadFanout()">FANOUT</button>
          </span>
          <span class="cap mono">{{ shown.length }}</span>
        </div>
        <template v-if="tab==='fanout'">
          <div v-for="g in fanoutGroups" :key="g.group" class="q-item" :class="{active:fanoutDetail?.group===g.group}" @click="openFanout(g.group)">
            <div class="mono q-id">{{ g.group }}</div>
            <div class="mono q-slot">{{ g.tasks }} 方案 · 已采纳 {{ g.accepted }}</div>
          </div>
          <div v-if="!fanoutGroups.length" class="empty mono">NO FANOUT GROUPS</div>
        </template>
        <template v-else>
        <div v-for="t in shown" :key="t.id" class="q-item" :class="{active:current?.id===t.id}" @click="select(t)">
          <div class="q-top"><span class="mono q-proj">{{ t.project }}</span><span class="mono q-agent">{{ t.agent_type }}</span></div>
          <div class="mono q-id">{{ t.id }}</div>
          <div class="mono q-slot">{{ t.state }} · {{ t.slot_id || 'AUTO' }} · #{{ t.attempt }}<span v-if="t.kind==='probe'"> · PROBE</span><span v-if="t.fanout_group"> · {{ t.fanout_group }}</span></div>
          <div class="mono q-time">{{ fmt(t.finished_at || t.created_at) }}</div>
        </div>
        <div v-if="!shown.length" class="empty mono">{{ tab==='pending'?'QUEUE EMPTY':(tab==='probes'?'NO PROBES':'NO HISTORY') }}</div>
        </template>
      </div>

      <div class="panel detail">
        <div class="panel-head">
          <span>{{ fanoutDetail ? 'FANOUT / '+fanoutDetail.group : (current ? 'REVIEW / '+current.id : 'NO SELECTION') }}</span>
          <div v-if="current && !fanoutDetail && tab==='pending' && canExecute" class="d-actions">
            <button class="btn-accept" @click="doAccept">✓ 采纳</button>
            <button class="btn-reject" @click="rejectDialog=true">✕ 驳回</button>
          </div>
        </div>
        <template v-if="fanoutDetail">
          <div class="d-section-label mono">// 并排对比 <span class="mono dim">· {{ fanoutDetail.count }} 个方案，采纳一个其余自动清理</span></div>
          <div class="fanout-grid">
            <div v-for="o in fanoutDetail.options" :key="o.id" class="fanout-card" :class="'s-'+o.state">
              <div class="fanout-head">
                <span class="mono">{{ o.id }}</span>
                <span class="mono dim">{{ o.agent_type }}</span>
                <span class="mono st" :class="'s-'+o.state">{{ o.state }}</span>
              </div>
              <div class="meta mono dim">exit={{ o.exit_code ?? '—' }} · merge={{ o.merge_state }} · ai={{ o.ai_review?.verdict || '—' }}/{{ o.ai_review?.risk_level || '—' }}</div>
              <div class="fanout-sec mono">
                <b>FILES ({{ o.files.length }})</b>
                <div class="fanout-scroll">{{ o.files.join('\n') || '（无文件变更）' }}</div>
              </div>
              <div class="fanout-sec mono">
                <b>REPORT</b>
                <div class="fanout-scroll">{{ (o.report || '（无报告）').slice(0, 1200) }}</div>
              </div>
              <div class="fanout-sec mono" v-if="o.stderr_tail">
                <b>STDERR</b>
                <div class="fanout-scroll danger">{{ o.stderr_tail }}</div>
              </div>
              <div v-if="o.acceptance_result?.length" class="fanout-sec mono">
                <b>ASSERT</b>
                <div v-for="(a,i) in o.acceptance_result" :key="i" :class="a.exit_code===0?'ok':'bad'">
                  [{{ a.exit_code===0?'PASS':'FAIL' }}] {{ (a.cmd||[]).join(' ') }}
                </div>
              </div>
              <button v-if="canExecute && ['review','review_human','review_ai'].includes(o.state)"
                      class="btn-accept fanout-btn" @click="acceptFanout(o)">✓ 采纳此方案</button>
            </div>
          </div>
        </template>
        <template v-else-if="current">
          <div class="d-meta">
            <span class="mono dim">PROJECT</span><span class="mono">{{ current.project }}</span>
            <span class="mono dim">AGENT</span><span class="mono">{{ current.agent_type }}</span>
            <span class="mono dim">STATE</span><span class="mono">{{ current.state }}</span>
            <span class="mono dim">FINISHED</span><span class="mono">{{ fmt(current.finished_at) }}</span>
            <span class="mono dim">KIND</span><span class="mono">{{ current.kind || 'biz' }}</span>
            <span class="mono dim">MERGE</span><span class="mono" :class="'ms-'+(current.merge_state||'unknown')">{{ current.merge_state || 'unknown' }}</span>
            <span v-if="current.note" class="mono dim">NOTE</span><span v-if="current.note" class="mono">{{ current.note }}</span>
          </div>
          <div v-if="current.warning" class="d-warn mono">
            ⚠ {{ current.warning }}
            <button v-if="canExecute && current.state==='accepted'" class="btn-ghost" @click="doRetryMerge">↻ 重试合并</button>
          </div>
          <div v-if="aiReview" class="d-section-label mono">// AI 初审 <span class="mono dim">· {{ aiReview.verdict }} · 风险 {{ (aiReview.risk_level || 'medium').toUpperCase() }} · {{ aiReview.model || '—' }}</span></div>
          <div v-if="aiReview" class="d-block mono ai-block">
            <div>verdict: <b>{{ aiReview.verdict }}</b>　score: {{ aiReview.score ?? '—' }}　risk: <b :class="'risk-'+(aiReview.risk_level||'medium')">{{ (aiReview.risk_level || 'medium').toUpperCase() }}</b></div>
            <div v-if="(aiReview.reasons||[]).length" class="ai-reasons">
              理由：
              <div v-for="(r,i) in aiReview.reasons" :key="i">· {{ r }}</div>
            </div>
            <div v-if="aiReview.comments">意见：{{ aiReview.comments }}</div>
            <div v-if="aiReview.suggestions">建议：{{ aiReview.suggestions }}</div>
            <div v-if="aiReview.held_for_human" class="amber">已留人工：{{ aiReview.held_for_human === 'high_risk' ? '高风险强制人审' : '低风险抽样' }}</div>
            <div v-if="aiReview.escalated" class="amber">已超重排上限，转人工裁决</div>
            <div v-if="aiReview.override_by">人工改判：{{ aiReview.original_verdict }} → {{ aiReview.verdict }}（{{ aiReview.override_by }}）</div>
          </div>
          <div v-if="failureAttr" class="d-section-label mono">// 失败归因 <span class="mono dim">· {{ failureAttr.exit_class }}</span></div>
          <div v-if="failureAttr" class="d-block mono fail-block">
            <div>exit_class: <b>{{ failureAttr.exit_class }}</b>　exit_code: {{ failureAttr.exit_code }}</div>
            <div v-if="failureAttr.self_report">agent 自述：{{ failureAttr.self_report }}</div>
            <div v-if="failureAttr.stderr_tail">stderr 尾：{{ failureAttr.stderr_tail }}</div>
          </div>
          <div class="d-section-label mono">// 验收清单 <span class="mono dim">· {{ doneCount }}/{{ accItems.length }} 已勾选</span></div>
          <div class="acc-list">
            <label v-for="(it,i) in accItems" :key="i" class="acc-item" :class="{done:it.done}">
              <input type="checkbox" :checked="it.done" @change="toggleAcc(i)" :disabled="tab!=='pending'" />
              <span>{{ it.text }}</span>
            </label>
            <div v-if="!accItems.length" class="mono dim">（本任务无结构化验收标准，详见任务指令）</div>
          </div>
          <div class="d-section-label mono">// 交付物 <span v-if="deliverables.found" class="mono dim">· {{ deliverables.count || 0 }} 文件</span></div>
          <div class="d-block mono" style="font-size:11px;max-height:120px">{{ deliverables.found ? (deliverables.files?.join('\n') || '（无文件变更，仅报告）') : '（本任务未归档交付物）' }}</div>
          <div v-if="previewUrl" class="preview-row"><button class="btn-ghost" @click="openPreview">▶ 效果预览（Runner 本机）</button><span class="mono dim">打开交付物中的 index.html</span></div>
          <div v-if="canExecute && deliverables.found" class="preview-row">
            <button class="btn-ghost" @click="applyMerge(true)">合并检查（dry run）</button>
            <button class="btn-accept" @click="applyMerge(false)">↳ 合并回主 repo</button>
            <span class="mono dim">在 Runner 本机用 git apply 应用归档 diff</span>
          </div>
          <div class="d-section-label mono">// 人话摘要 <span class="mono dim">· 给老板/产品经理看</span></div>
          <div class="d-block plain-summary">{{ plainSummary || '（暂无报告，摘要不可用）' }}</div>
          <div class="d-section-label mono">// AGENT REPORT <span v-if="reportInfo.found" class="mono dim">· {{ reportInfo.content.length }} chars</span></div>
          <div class="d-block mono" :class="{'report-fallback':!reportInfo.found || reportInfo.content.includes('agent 未生成')}">{{ reportInfo.content || '（暂无 agent 报告）' }}</div>
          <div class="d-section-label mono">// 验收断言 <span class="mono dim">· {{ assertItems.length }} 条{{ logInfo.cli_version ? ' · '+logInfo.cli_version : '' }}</span></div>
          <div v-if="assertItems.length" class="d-block mono">
            <div v-for="(a,i) in assertItems" :key="i" class="assert-row" :class="a.exit_code===0?'ok':'bad'">
              <span>[{{ a.exit_code===0 ? 'PASS' : 'FAIL' }}]</span>
              <span>{{ (a.cmd||[]).join(' ') }} → exit {{ a.exit_code }}</span>
              <div v-if="a.stdout_tail" class="dim assert-tail">{{ a.stdout_tail }}</div>
            </div>
          </div>
          <div v-else class="d-block mono">（本任务未声明验收断言）</div>
          <div class="d-section-label mono">// 日志尾 <span class="mono dim">· Runner 回传摘要{{ logInfo.elapsed_seconds!=null ? ' · '+logInfo.elapsed_seconds.toFixed(1)+'s' : '' }}</span></div>
          <div class="d-block mono log-block">{{ logInfo.found ? ((logInfo.stderr_tail||'') + (logInfo.stdout_tail ? '\n--- stdout ---\n'+logInfo.stdout_tail : '')) || '（无日志输出）' : '（本任务未回传日志摘要）' }}</div>
          <div class="d-section-label mono">// TASK INSTRUCTION</div>
          <pre class="d-block">{{ current.prompt }}</pre>
          <div class="d-section-label mono">// DIFF PATCH</div>
          <div class="d-block diff mono">{{ diffText || '// diff not available in stage 1 — review via GitLab' }}</div>
        </template>
        <div v-else class="empty mono">SELECT A TASK FROM QUEUE →</div>
      </div>
    </div>

    <el-dialog v-model="rejectDialog" title="驳回原因">
      <el-input v-model="rejectNote" type="textarea" :rows="3" placeholder="请说明驳回原因…" />
      <template #footer><button class="btn-ghost" @click="rejectDialog=false">取消</button><button class="btn-reject" @click="doReject">确定驳回</button></template>
    </el-dialog>
  </div>
</template>
<script setup>
import { ref, computed, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, localAgent } from '../api'
import { useAuthStore } from '../stores/auth'
const auth = useAuthStore()
const canExecute = computed(() => auth.role === 'supervisor' || auth.canExecute)
const list = ref([]), history = ref([]), probes = ref([]), current = ref(null), diffText = ref('')
const fanoutGroups = ref([]), fanoutDetail = ref(null)
const reportInfo = ref({ found:false, content:'' })
const logInfo = ref({ found:false, stdout_tail:'', stderr_tail:'', elapsed_seconds:null,
                      acceptance_result:[], cli_version:null })
const assertItems = computed(() => logInfo.value?.acceptance_result || [])
const plainSummary = ref('')
const deliverables = ref({ found:false, files:[] })
const slotList = ref([])
const aiReview = computed(() => (current.value?.ai_review && typeof current.value.ai_review === 'object') ? current.value.ai_review : null)
const failureAttr = computed(() => {
  const fromTask = current.value?.failure_attribution
  if (fromTask) return fromTask
  const fromLogs = logInfo.value?.failure_attribution
  return fromLogs || null
})
// 效果预览：交付物归档在 Runner 本机，经其 8050 服务直连打开
const previewUrl = computed(() => {
  if (!current.value || !deliverables.value.found) return ''
  const files = deliverables.value.files || []
  const entry = files.find(f => /(^|\/)index\.html$/i.test(f))
  if (!entry) return ''
  const slot = slotList.value.find(s => s.slot_id === current.value.slot_id)
  const base = slot?.agent_url
  if (!base) return ''
  return `${base.replace(/\/$/,'')}/deliverables/${current.value.id}/preview?entry=${encodeURIComponent(entry)}`
})
const accItems = ref([])   // [{text, done}]
const doneCount = computed(() => accItems.value.filter(x=>x.done).length)
function parseAcc(text){
  if(!text) return []
  return text.split('\n').map(l=>l.trim()).filter(Boolean).map(l=>{
    const m = l.match(/^-\s*\[([ xX])\]\s*(.*)$/)
    return m ? { text:m[2], done:m[1].toLowerCase()==='x' } : { text:l.replace(/^[-*]\s*/,''), done:false }
  })
}
function accToMd(){ return accItems.value.map(x=>`- [${x.done?'x':' '}] ${x.text}`).join('\n') }
async function toggleAcc(i){
  accItems.value[i].done = !accItems.value[i].done
  try { await api.updateAcceptance(current.value.id, accToMd()) } catch(e){ ElMessage.error('保存验收状态失败') }
}
const tab = ref('pending'), rejectDialog = ref(false), rejectNote = ref('')
const shown = computed(() => tab.value === 'pending' ? list.value : (tab.value === 'probes' ? probes.value : history.value))
function fmt(t){ return t ? new Date(t).toLocaleString('zh-CN') : '—' }
async function load(){
  list.value = (await api.reviewList()).filter(t => t.kind !== 'probe')
  try { slotList.value = await api.listSlots() } catch(e){ /* 预览基址拿不到则隐藏按钮 */ }
}
function openPreview(){ if (previewUrl.value) window.open(previewUrl.value, '_blank') }
async function applyMerge(dryRun){
  if (!dryRun) {
    await ElMessageBox.confirm('确认把归档 diff 应用回 Runner 本机主 repo？请先确认 dry run 通过。', 'MERGE', {type:'warning'})
  }
  try {
    const slot = slotList.value.find(s => s.slot_id === current.value?.slot_id)
    const base = slot?.agent_url
    if (!base) throw new Error('该任务无 Runner 本机地址')
    const r = await localAgent.post('/merge/apply', { task_id: current.value.id, dry_run: dryRun })
    if (!r.ok) throw new Error(r.reason + (r.detail ? ': ' + r.detail.slice(0,200) : ''))
    ElMessage.success(dryRun ? '合并检查通过（未改文件）' : '已合并回主 repo')
  } catch(e) { ElMessage.error('合并失败：' + (e.message || e)) }
}
async function loadHistory(){
  try {
    const all = await api.listTasks()
    history.value = all.filter(t => t.kind !== 'probe' && ['accepted','rejected','failed','review'].includes(t.state))
                       .sort((a,b) => new Date(b.finished_at||b.created_at) - new Date(a.finished_at||a.created_at))
                       .slice(0,50)
  } catch(e){ history.value = [] }
}
async function loadProbes(){
  try { probes.value = (await api.listTasks({ kind:'probe' })).slice(0,50) } catch(e){ probes.value = [] }
}
async function loadFanout(){
  fanoutDetail.value = null
  try { fanoutGroups.value = await api.fanoutGroups() } catch(e){ fanoutGroups.value = [] }
}
async function openFanout(group){
  current.value = null
  try { fanoutDetail.value = await api.fanoutDetail(group) } catch(e){ ElMessage.error('加载对比组失败') }
}
async function acceptFanout(o){
  await ElMessageBox.confirm(`采纳 ${o.id}？其余方案将自动驳回/取消。`, 'FANOUT ACCEPT', {type:'warning'})
  try {
    const r = await api.fanoutAccept(fanoutDetail.value.group, o.id, 'fan-out 择优')
    ElMessage.success(`已采纳，清理 ${r.cleaned.length} 个落选方案`)
  } catch(e) { ElMessage.error('采纳失败：' + (e.response?.data?.message || e.message)) }
  await loadFanout(); await load()
}
async function select(t){
  current.value = t; fanoutDetail.value = null
  diffText.value = ''; reportInfo.value = { found:false, content:'' }
  plainSummary.value = ''
  logInfo.value = { found:false, stdout_tail:'', stderr_tail:'', elapsed_seconds:null,
                    acceptance_result:[], cli_version:null }
  accItems.value = parseAcc(t.acceptance)
  const [rep, sum, del, logs] = await Promise.allSettled([
    api.reviewReport(t.id), api.plainSummary(t.id), api.reviewDeliverables(t.id), api.reviewLogs(t.id),
  ])
  if (rep.status === 'fulfilled') reportInfo.value = rep.value
  if (sum.status === 'fulfilled') plainSummary.value = sum.value.summary || ''
  deliverables.value = del.status === 'fulfilled' ? del.value : { found:false, files:[] }
  if (logs.status === 'fulfilled') logInfo.value = logs.value
}
async function doRetryMerge(){
  try { await api.retryMerge(current.value.id); ElMessage.success('已重试合并') }
  catch(e){ ElMessage.error('重试合并失败') }
  await load(); await loadHistory()
}
async function doAccept(){
  await ElMessageBox.confirm('确认采纳？采纳后会把归档 diff 自动合并回执行机主仓并 commit。','ACCEPT',{type:'warning'})
  await api.accept({task_id:current.value.id}); ElMessage.success('已采纳'); current.value=null; load()
}
async function doReject(){
  await api.reject({task_id:current.value.id,note:rejectNote.value}); rejectDialog.value=false; rejectNote.value=''; ElMessage.success('已驳回'); current.value=null; load()
}
onMounted(load)
</script>
<style scoped>
.page-head { margin-bottom:22px; }
.review-grid { display:grid; grid-template-columns:340px 1fr; gap:18px; align-items:start; }
.queue .panel-head, .detail .panel-head { min-height:48px; }
.q-item { padding:13px 16px; border-bottom:1px solid var(--line-soft); cursor:pointer; transition:background .15s; }
.q-item:hover { background:var(--surface-2); }
.q-item.active { background:var(--surface-3); box-shadow:inset 3px 0 0 var(--accent); }
.q-top { display:flex; justify-content:space-between; }
.q-proj { color:var(--accent); font-size:12px; font-weight:600; }
.q-agent { color:var(--text-mute); font-size:9px; }
.q-id { color:var(--text-dim); font-size:11px; margin-top:5px; }
.q-slot { color:var(--text-mute); font-size:9px; margin-top:3px; }
.empty { padding:40px; text-align:center; color:var(--text-mute); }
.d-actions { display:flex; gap:8px; }
.preview-row { display:flex; align-items:center; gap:12px; margin:8px 0 12px; }
.plain-summary { font-family:var(--font-body); font-size:12px; line-height:1.7; white-space:pre-wrap; color:var(--text); border-left:3px solid var(--accent); padding:10px 14px; background:var(--surface-2); }
.btn-accept { background:var(--accent); border:1px solid var(--accent); color:var(--bg-deep); font-family:var(--font-display); font-weight:700; font-size:11px; padding:6px 12px; cursor:pointer; }
.btn-reject { background:transparent; border:1px solid var(--danger); color:var(--danger); font-family:var(--font-display); font-weight:600; font-size:11px; padding:6px 12px; cursor:pointer; }
.btn-ghost { background:transparent; border:1px solid var(--line); color:var(--text-dim); font-size:11px; padding:7px 12px; cursor:pointer; margin-right:8px; }
.d-meta { display:grid; grid-template-columns:auto 1fr auto 1fr; gap:10px; padding:16px 20px; font-size:12px; align-items:center; border-bottom:1px solid var(--line-soft); }
.dim { color:var(--text-mute); font-size:9px; letter-spacing:1px; }
.d-section-label { font-size:10px; color:var(--accent); letter-spacing:1px; padding:16px 20px 6px; }
.d-block { margin:0 20px 6px; padding:14px; background:var(--bg-deep); font-size:12px; line-height:1.7; color:var(--text-dim); white-space:pre-wrap; max-height:220px; overflow:auto; border-radius:var(--radius); }
.d-block.report-fallback { color:var(--text-mute); font-style:italic; }
.d-warn { margin:12px 20px 0; padding:10px 14px; border:1px solid var(--danger); background:rgba(255,91,74,.10); color:var(--danger); font-size:12px; display:flex; align-items:center; gap:12px; }
.ms-merged { color:var(--accent); }
.ms-failed, .ms-skipped { color:var(--danger); }
.ms-pending { color:var(--amber); }
.ms-unknown, .ms-not_required { color:var(--text-mute); }
.ai-block { border-left:3px solid var(--accent); }
.fail-block { border-left:3px solid var(--danger); }
.log-block { max-height:160px; font-size:11px; }
.assert-row { display:flex; flex-wrap:wrap; gap:8px; padding:3px 0; font-size:11px; }
.assert-row.ok { color:var(--accent); }
.assert-row.bad { color:var(--danger); }
.assert-tail { width:100%; color:var(--text-mute); white-space:pre-wrap; max-height:60px; overflow:auto; }
.amber { color:var(--amber); }
.risk-high { color:var(--danger); }
.risk-medium { color:var(--amber); }
.risk-low { color:var(--accent); }
.ai-reasons { margin-top:4px; color:var(--text-dim); }
.ai-reasons div { margin-left:8px; }
.fanout-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:14px; padding:10px 20px 20px; align-items:start; }
.fanout-card { border:1px solid var(--line); background:var(--bg-deep); padding:12px 14px; display:flex; flex-direction:column; gap:8px; }
.fanout-card.s-accepted { border-color:var(--accent); }
.fanout-card.s-failed { border-color:var(--danger); }
.fanout-head { display:flex; justify-content:space-between; align-items:center; gap:8px; font-size:11px; }
.fanout-sec { font-size:10px; color:var(--text-dim); }
.fanout-sec b { color:var(--accent); letter-spacing:1px; font-weight:600; }
.fanout-scroll { margin-top:4px; max-height:110px; overflow:auto; white-space:pre-wrap; background:var(--surface); padding:6px 8px; color:var(--text-mute); }
.fanout-scroll.danger { color:var(--danger); }
.fanout-btn { margin-top:4px; }
.meta { font-size:10px; }
.acc-list { margin:2px 20px 8px; padding:10px 14px; background:var(--surface-2); border:1px solid var(--line-soft); border-radius:var(--radius); }
.acc-item { display:flex; align-items:flex-start; gap:9px; padding:5px 0; font-size:12px; line-height:1.5; color:var(--text-dim); cursor:pointer; }
.acc-item input { margin-top:2px; accent-color:var(--accent); cursor:pointer; }
.acc-item.done span { color:var(--text-mute); text-decoration:line-through; }
.acc-item input:disabled { cursor:default; }
.diff { color:var(--text-mute); }
.tabs { display:flex; gap:4px; }
.tabs button { background:transparent; border:1px solid transparent; color:var(--text-mute); font-family:var(--font-data); font-size:10px; letter-spacing:1px; padding:4px 8px; cursor:pointer; }
.tabs button.on { color:var(--accent); border-color:var(--accent-deep); }
.q-time { color:var(--text-mute); font-size:9px; margin-top:3px; }
@media(max-width:900px){ .review-grid{ grid-template-columns:1fr; } }
</style>
