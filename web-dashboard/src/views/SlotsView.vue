<template>
  <div>
    <div class="page-head stagger">
      <div>
        <h1 class="page-title"><span class="idx">01</span>工位总览</h1>
        <div class="page-sub">SLOT MATRIX / LIVE TELEMETRY</div>
      </div>
      <div class="head-actions">
        <span class="mono conn" :class="{ on: slots.connected }">
          <span class="status-dot" :class="{ on: slots.connected }"></span>
          {{ slots.connected ? 'SSE STREAM ACTIVE' : 'RECONNECTING…' }}
        </span>
        <button class="btn-ghost" @click="slots.load">↻ REFRESH</button>
        <button v-if="auth.role==='supervisor'" class="btn-solid" @click="$router.push('/plans?open=1')">✦ 说需求 / 传方案</button>
        <button v-if="auth.role==='supervisor'" class="btn-ghost" @click="nlDlg=true">✦ 自然语言建 SLOT</button>
        <button v-if="auth.role==='supervisor'" class="btn-ghost" @click="openCreate">+ ADD SLOT</button>
        <button v-if="auth.role==='supervisor'" class="btn-solid" @click="$router.push('/tasks/new')">+ 新建任务</button>
      </div>
    </div>

    <!-- summary strip -->
    <div class="summary stagger">
      <div class="sum-cell" v-for="s in summary" :key="s.label">
        <div class="sum-num mono" :style="{color:s.color}">{{ s.value }}</div>
        <div class="sum-label mono">{{ s.label }}</div>
      </div>
    </div>

    <!-- slot matrix -->
    <div class="slot-matrix stagger">
      <div v-for="(s,i) in slots.list" :key="s.slot_id" class="slot-card" :class="'st-'+s.state">
        <div class="slot-light"></div>
        <div class="slot-body">
          <div class="slot-top">
            <span class="slot-id mono" @click="openLogin(s)">{{ (s.label || s.slot_id).toUpperCase() }}</span>
            <span class="slot-state mono" :class="{'disabled-slot':s.enabled===false}">{{ s.enabled===false ? 'DISABLED' : stateLabel(s.state) }}</span>
          </div>
          <div class="slot-sub mono">{{ s.slot_id.toUpperCase() }} <span v-if="s.agent_type">· {{ s.agent_type.toUpperCase() }}</span></div>
          <div class="slot-host mono">RUNNER / {{ s.runner_host }} <span v-if="s.agent_url">· {{ s.agent_url.replace('http://','').replace(':8050','') }}</span></div>
          <div class="slot-net mono">
            <span class="net-dot" :class="{on:s.runner_online}"></span>
            <span :class="s.runner_online?'net-on':'net-off'">{{ s.runner_online ? 'ONLINE' : 'OFFLINE' }}</span>
            <span v-if="s.runner_last_seen" class="dim">· {{ fmtSeen(s.runner_last_seen) }}</span>
          </div>
          <div v-if="(s.agent_status||[]).length" class="agent-list">
            <div v-for="a in s.agent_status" :key="a.agent_type" class="agent-row">
              <span class="agent-name mono">{{ a.agent_type }}</span>
              <span class="agent-state mono" :class="{ok:a.logged_in}">{{ a.logged_in ? '已登录' : (a.reason==='probe_unknown' ? '状态未知' : (a.reason || '未登录')) }}</span>
            </div>
          </div>
          <div class="slot-task">
            <span class="mono dim">TASK</span>
            <span class="mono task-id">{{ s.task_id || '—— UNASSIGNED ——' }}</span>
          </div>
          <div class="slot-bar"><div class="slot-bar-fill" :style="{width: barWidth(s.state)}"></div></div>
          <div class="slot-foot">
            <span class="mono dim">SEQ {{ String(i+1).padStart(2,'0') }} <span v-if="s.dynamic">· DYN</span></span>
            <span class="slot-actions">
              <button class="release" @click="openLogin(s)">LOGIN ⌁</button>
              <button v-if="auth.role==='supervisor'" class="release" :class="{'warn':s.enabled===false}" @click="toggleEnabled(s)">{{ s.enabled===false ? 'ENABLE' : 'DISABLE' }}</button>
              <button v-if="auth.role==='supervisor' && s.dynamic" class="release" @click="openRename(s)">RENAME</button>
              <button v-if="auth.role==='supervisor' && s.dynamic" class="release danger" @click="removeSlot(s)">DEL</button>
              <button v-if="auth.role==='supervisor'" class="release" :disabled="s.state==='idle'" @click="release(s.slot_id)">RELEASE ⌁</button>
            </span>
          </div>
        </div>
      </div>
      <div v-if="!slots.list.length" class="empty mono">NO SLOTS REGISTERED</div>
    </div>

    <!-- 自然语言建工位 -->
    <el-dialog v-model="nlDlg" title="自然语言建 SLOT / 告诉 AFS 你要什么工位" width="560px">
      <p class="dim mono">像跟我说话一样描述，例如：“在 PC-A 上建一个测试工位，叫 01-Asus，用 doubao，负责 code 和 test”。</p>
      <el-input v-model="nlText" type="textarea" :rows="3" placeholder="用中文描述要建的工位…" />
      <div v-if="nlPreview.slot_id" class="nl-preview mono">
        <div>解析结果（{{ nlPreview.source === 'gateway' ? '网关解析' : '规则兜底' }}）：</div>
        <div>SLOT ID: <b>{{ nlPreview.slot_id }}</b>　机器: <b>{{ nlPreview.runner_host }}</b></div>
        <div>显示名: <b>{{ nlPreview.label }}</b>　agent: <b>{{ nlPreview.agent_type }}</b></div>
        <div>caps: <b>{{ (nlPreview.caps||[]).join(', ') }}</b>　group: <b>{{ nlPreview.group }}</b></div>
        <div>登录台地址: <el-input v-model="nlPreview.agent_url" size="small" placeholder="http://10.0.0.12:8050" style="width:260px;display:inline-block" /></div>
      </div>
      <template #footer>
        <button class="btn-ghost" @click="nlDlg=false">取消</button>
        <button v-if="!nlPreview.slot_id" class="btn-solid" :disabled="!nlText || nlBusy" @click="doParse">{{ nlBusy?'解析中…':'解析' }}</button>
        <template v-else>
          <button class="btn-ghost" @click="nlPreview={}">重输</button>
          <button class="btn-solid" @click="doNlCreate">确认创建</button>
        </template>
      </template>
    </el-dialog>

    <!-- 新增工位 -->
    <el-dialog v-model="createDlg" title="ADD SLOT / 新增工位" width="480px">
      <el-form label-width="100px">
        <el-form-item label="Slot ID"><el-input v-model="form.slot_id" placeholder="slot-05" /></el-form-item>
        <el-form-item label="Runner Host"><el-input v-model="form.runner_host" placeholder="PC-A" /></el-form-item>
        <el-form-item label="显示名"><el-input v-model="form.label" placeholder="可选" /></el-form-item>
        <el-form-item label="能力 caps">
          <el-select v-model="form.caps" multiple style="width:100%">
            <el-option v-for="c in ['code','test','doc','ops']" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="Agent">
          <el-select v-model="form.agent_type" clearable style="width:100%">
            <el-option v-for="a in ['qoder','qwen_code','codebuddy','doubao_api']" :key="a" :label="a" :value="a" />
          </el-select>
        </el-form-item>
        <el-form-item label="Group"><el-input v-model="form.group" placeholder="default" /></el-form-item>
      </el-form>
      <template #footer>
        <button class="btn-ghost" @click="createDlg=false">取消</button>
        <button class="btn-solid" :disabled="!form.slot_id" @click="doCreate">CREATE</button>
      </template>
    </el-dialog>

    <!-- 改名 -->
    <el-dialog v-model="renameDlg" title="RENAME SLOT" width="420px">
      <el-form label-width="90px">
        <el-form-item label="新显示名"><el-input v-model="renameVal" /></el-form-item>
      </el-form>
      <template #footer>
        <button class="btn-ghost" @click="renameDlg=false">取消</button>
        <button class="btn-solid" :disabled="!renameVal" @click="doRename">SAVE</button>
      </template>
    </el-dialog>

    <!-- 登录认证：跳转到该机器的 8050 登录台网页 -->
    <el-dialog v-model="loginDlg" :title="'AGENT LOGIN / '+(loginSlot?.slot_id||'')" width="560px">
      <div class="login-guide mono">
        <p>工位 <b>{{ loginSlot?.slot_id }}</b> · 机器 <b>{{ loginSlot?.runner_host }}</b> · 绑定 CLI <b class="accent">{{ loginSlot?.agent_type || '未指定' }}</b></p>
        <p class="dim">这个工位只用 <b>{{ loginSlot?.agent_type || '指定 CLI' }}</b>。点击跳转会直接打开该机器登录台并定位到这个 CLI，不会列出其它工具。AFS 不读取凭据。</p>
        <div class="login-url mono">{{ loginUrl }}/?agent={{ loginSlot?.agent_type || '' }}&slot={{ loginSlot?.slot_id || '' }}</div>
        <button class="btn-solid" @click="openMachineLogin">↗ 跳转到 {{ loginSlot?.runner_host }} 登录台</button>
        <p class="dim">若打不开：确认该机器 Runner 常驻在线、8050 端口未被防火墙拦截。</p>
      </div>
      <template #footer>
        <button class="btn-ghost" @click="closeLogin">关闭</button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { computed, ref, onMounted, onUnmounted } from 'vue'
import { ElMessageBox, ElMessage } from 'element-plus'
import { useAuthStore } from '../stores/auth'
import { useSlotsStore } from '../stores/slots'
import { api } from '../api'
const auth = useAuthStore(); const slots = useSlotsStore()

const createDlg = ref(false), renameDlg = ref(false), loginDlg = ref(false)
const nlDlg = ref(false), nlText = ref(''), nlPreview = ref({}), nlBusy = ref(false)
async function doParse(){
  nlBusy.value = true
  try { nlPreview.value = await api.parseSlotText(nlText.value); if(!nlPreview.value.slot_id) ElMessage.error('未解析出 slot_id，请换个说法') }
  catch(e){ ElMessage.error('解析失败') }
  finally { nlBusy.value = false }
}
async function doNlCreate(){
  await api.createSlot({ ...nlPreview.value })
  nlDlg.value=false; nlText.value=''; nlPreview.value={}; ElMessage.success('工位已创建'); slots.load()
}
const loginSlot = ref(null), renameTarget = ref(null), renameVal = ref('')
const form = ref({ slot_id:'', runner_host:'PC-A', label:'', caps:[], agent_type:'', group:'default' })

// 登录：跳到该机器的 8050 网页（Runner 本机服务），在那台机器的网页上确认
const loginUrl = computed(() => {
  const au = loginSlot.value?.agent_url
  if (au) return /^https?:\/\//.test(au) ? au.replace(/\/$/,'') : `http://${au}`
  const host = loginSlot.value?.runner_host || ''
  return /^https?:\/\//.test(host) ? host.replace(/\/$/,'') : `http://${host}:8050`
})
function openMachineLogin(){
  const q = new URLSearchParams()
  if (loginSlot.value?.agent_type) q.set('agent', loginSlot.value.agent_type)
  if (loginSlot.value?.slot_id) q.set('slot', loginSlot.value.slot_id)
  window.open(loginUrl.value + '/?' + q.toString(), '_blank')
}
function closeLogin(){ loginDlg.value=false }

function openCreate(){ form.value={slot_id:'',runner_host:'PC-A',label:'',caps:[],agent_type:'',group:'default'}; createDlg.value=true }
function openRename(s){ renameTarget.value=s; renameVal.value=s.label||s.slot_id; renameDlg.value=true }
function openLogin(s){ loginSlot.value=s; loginDlg.value=true }
async function doCreate(){
  await api.createSlot({ ...form.value, caps: form.value.caps })
  createDlg.value=false; ElMessage.success('工位已创建'); slots.load()
}
async function doRename(){
  await api.renameSlot(renameTarget.value.slot_id, renameVal.value)
  renameDlg.value=false; ElMessage.success('已改名'); slots.load()
}
async function toggleEnabled(s){
  await api.setSlotEnabled(s.slot_id, s.enabled===false)
  ElMessage.success(`${s.slot_id} 已${s.enabled===false?'启用':'禁用'}（派单自动跳过禁用的工位）`)
  slots.load()
}
async function removeSlot(s){
  await ElMessageBox.confirm(`确认删除动态工位 ${s.slot_id}？`,'DELETE SLOT',{type:'warning'})
  await api.deleteSlot(s.slot_id); ElMessage.success('已删除'); slots.load()
}

const summary = computed(() => {
  const list = slots.list
  const count = (st) => list.filter(s => s.state === st).length
  return [
    { label:'TOTAL', value: list.length, color:'var(--text)' },
    { label:'RUNNING', value: count('running'), color:'var(--accent)' },
    { label:'REVIEW', value: count('review'), color:'var(--amber)' },
    { label:'FAILED', value: count('failed'), color:'var(--danger)' },
    { label:'IDLE', value: count('idle'), color:'var(--text-mute)' },
    { label:'OFFLINE', value: list.filter(s => !s.runner_online).length, color:'var(--danger)' },
  ]
})
function fmtSeen(t){ return t ? new Date(t).toLocaleTimeString('zh-CN') : '' }
function stateLabel(s){ return ({running:'RUN',review:'REVIEW',failed:'FAIL',accepted:'DONE',rejected:'REJECT',idle:'IDLE',offline:'OFFLINE'})[s] || s?.toUpperCase() }
function barWidth(s){ return ({running:'78%',review:'100%',failed:'100%',accepted:'100%',idle:'6%',rejected:'40%'})[s] || '6%' }
async function release(slot_id) {
  await ElMessageBox.confirm(`确认释放 ${slot_id} 的执行锁？`, 'RELEASE LOCK', { type:'warning' })
  await api.releaseLock(slot_id); ElMessage.success('已释放'); slots.load()
}
onMounted(() => { slots.load(); if (auth.token) slots.connectSSE(auth.token) })
onUnmounted(() => slots.disconnect())
</script>
<style scoped>
.page-head { display:flex; align-items:flex-end; justify-content:space-between; margin-bottom:22px; }
.head-actions { display:flex; align-items:center; gap:12px; }
.conn { font-size:10px; letter-spacing:.8px; color:var(--text-mute); display:flex; align-items:center; gap:7px; }
.conn.on { color:var(--accent); }
.btn-ghost { background:transparent; border:1px solid var(--line); color:var(--text-dim); font-family:var(--font-data); font-size:11px; padding:8px 12px; cursor:pointer; border-radius:var(--radius); }
.btn-ghost:hover { border-color:var(--accent); color:var(--accent); }
.btn-solid { background:var(--accent); border:1px solid var(--accent); color:var(--bg-deep); font-family:var(--font-display); font-weight:700; font-size:12px; padding:9px 16px; cursor:pointer; border-radius:var(--radius); }
.btn-solid:hover { background:var(--accent-deep); }

.summary { display:grid; grid-template-columns:repeat(6,1fr); border:1px solid var(--line); background:var(--surface); margin-bottom:18px; }
.sum-cell { padding:14px 18px; border-right:1px solid var(--line); }
.sum-cell:last-child { border-right:none; }
.sum-num { font-size:32px; font-weight:700; line-height:1; }
.sum-label { font-size:11px; color:var(--text-dim); letter-spacing:1.4px; margin-top:8px; font-weight:600; }

.slot-matrix { display:grid; grid-template-columns:repeat(auto-fill,minmax(320px,1fr)); gap:14px; }
.slot-card { display:flex; background:var(--surface); border:1px solid var(--line); min-height:158px; position:relative; overflow:hidden; transition:border-color .2s, transform .2s; }
.slot-card:hover { transform:translateY(-2px); border-color:var(--accent-deep); }
.slot-light { width:6px; flex:0 0 6px; background:var(--text-mute); }
.st-idle .slot-light { background:var(--text-dim); }
.st-running .slot-light { background:var(--accent); box-shadow:0 0 16px var(--accent); animation:pulse 1.8s infinite; }
.st-review .slot-light { background:var(--amber); box-shadow:0 0 14px var(--amber); }
.st-failed .slot-light { background:var(--danger); box-shadow:0 0 14px var(--danger); }
.st-accepted .slot-light { background:var(--blue); }
.slot-body { flex:1; padding:16px 18px; display:flex; flex-direction:column; }
.slot-top { display:flex; justify-content:space-between; align-items:center; }
.slot-id { font-size:17px; font-weight:700; letter-spacing:1px; color:var(--text); }
.slot-state { font-size:11px; font-weight:700; letter-spacing:1.2px; padding:4px 10px; border:1px solid var(--text-dim); color:var(--text-dim); border-radius:2px; }
.st-idle .slot-state { color:var(--text-dim); border-color:var(--text-dim); background:rgba(148,163,180,.10); }
.st-running .slot-state { color:var(--accent); border-color:var(--accent); background:rgba(61,214,198,.12); }
.st-review .slot-state { color:var(--amber); border-color:var(--amber); background:rgba(245,166,35,.12); }
.st-failed .slot-state { color:var(--danger); border-color:var(--danger); background:rgba(255,91,74,.12); }
.st-accepted .slot-state { color:var(--blue); border-color:var(--blue); }
.slot-sub { font-size:10px; color:var(--accent); margin-top:5px; letter-spacing:1px; opacity:.85; }
.slot-host { font-size:12px; color:var(--text-dim); margin-top:5px; letter-spacing:.5px; }
.slot-net { display:flex; align-items:center; gap:7px; font-size:10px; letter-spacing:1px; margin-top:6px; }
.net-dot { width:7px; height:7px; border-radius:50%; background:var(--danger); flex:0 0 7px; }
.net-dot.on { background:var(--accent); box-shadow:0 0 8px var(--accent); }
.net-on { color:var(--accent); }
.net-off { color:var(--danger); }
.slot-task { margin-top:14px; display:flex; flex-direction:column; gap:4px; }
.dim { color:var(--text-dim); font-size:11px; letter-spacing:1px; }
.task-id { font-size:13px; color:var(--text); }
.slot-bar { height:4px; background:var(--surface-3); margin-top:auto; }
.slot-bar-fill { height:100%; background:var(--accent); transition:width .5s; }
.st-review .slot-bar-fill { background:var(--amber); }
.st-failed .slot-bar-fill { background:var(--danger); }
.slot-foot { display:flex; justify-content:space-between; align-items:center; margin-top:12px; }
.release { background:none; border:1px solid transparent; color:var(--accent); font-family:var(--font-data); font-size:11px; font-weight:600; cursor:pointer; letter-spacing:.6px; padding:4px 6px; }
.release:hover:not(:disabled) { border-color:var(--accent-deep); }
.release:disabled { color:var(--text-mute); cursor:not-allowed; }
.release.danger { color:var(--danger); }
.release.warn { color:var(--amber); }
.slot-state.disabled-slot { color:var(--text-mute); border-color:var(--text-mute); background:rgba(148,163,180,.06); }
.slot-actions { display:flex; gap:6px; align-items:center; }
.slot-id { cursor:pointer; }
.slot-id:hover { color:var(--accent); }
.login-guide { font-size:12px; line-height:1.7; color:var(--text-dim); }
.login-guide b { color:var(--accent); }
.login-guide b.accent { color:var(--accent); font-size:13px; }
.login-guide p { margin:0 0 10px; }
.login-guide .cmd { background:var(--bg-deep); border:1px solid var(--line); padding:12px 14px; color:var(--accent); font-size:12px; border-radius:var(--radius); overflow-x:auto; }
.login-guide code { color:var(--amber); }
.login-status { display:flex; align-items:center; gap:9px; padding:10px 12px; margin:12px 0; border:1px solid var(--line); font-size:11px; letter-spacing:.5px; }
.login-status.logged_in { color:var(--accent); border-color:var(--accent-deep); }
.login-status.in_progress { color:var(--amber); border-color:var(--amber); }
.login-status.failed { color:var(--danger); border-color:var(--danger); }
.agent-list { display:flex; flex-direction:column; gap:6px; margin:12px 0; }
.agent-row { display:flex; align-items:center; gap:10px; padding:8px 11px; border:1px solid var(--line); font-size:11px; }
.agent-name { color:var(--text); min-width:90px; }
.agent-state { color:var(--text-mute); flex:1; }
.agent-state.ok { color:var(--accent); }
.btn-mini { background:transparent; border:1px solid var(--line); color:var(--accent); font-family:var(--font-data); font-size:9px; padding:3px 8px; cursor:pointer; }
.btn-mini:hover { border-color:var(--accent); }
.nl-preview { margin-top:14px; padding:12px 14px; border:1px solid var(--accent-deep); background:var(--bg-deep); font-size:11px; line-height:1.9; }
.nl-preview b { color:var(--accent); }
.login-url { padding:10px 12px; margin:12px 0; background:var(--bg-deep); border:1px solid var(--line); color:var(--accent); font-size:12px; word-break:break-all; }
.empty { border:1px dashed var(--line); padding:40px; text-align:center; color:var(--text-mute); grid-column:1/-1; }
@keyframes pulse { 0%,100%{opacity:1} 50%{opacity:.35} }
</style>
