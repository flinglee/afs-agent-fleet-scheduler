<template>
  <div class="m">
    <header class="m-head">
      <div>
        <div class="m-title">AFS · 移动审批</div>
        <div class="m-sub mono">{{ auth.user || '—' }} · {{ clock }}</div>
      </div>
      <div class="m-head-actions">
        <button class="m-btn ghost" :disabled="loading" @click="load">刷新</button>
        <button class="m-btn ghost" @click="goFull">完整版</button>
      </div>
    </header>

    <div v-if="error" class="m-error mono">{{ error }}</div>

    <!-- 晨报 -->
    <section class="m-card">
      <div class="m-card-head mono">// 晨报 · 近 24h</div>
      <div class="m-kpis">
        <div class="m-kpi"><b class="mono">{{ report.accepted }}</b><span>采纳</span></div>
        <div class="m-kpi"><b class="mono">{{ report.failed }}</b><span>失败</span></div>
        <div class="m-kpi"><b class="mono">{{ report.highRisk }}</b><span>高风险</span></div>
        <div class="m-kpi"><b class="mono">{{ report.notLanded }}</b><span>未落地</span></div>
        <div class="m-kpi"><b class="mono">{{ report.pending }}</b><span>待决策</span></div>
      </div>
      <button class="m-btn primary block" :disabled="pushing" @click="push">
        {{ pushing ? '推送中…' : '推送晨报到通知渠道' }}
      </button>
      <div v-if="pushMsg" class="m-note mono">{{ pushMsg }}</div>
    </section>

    <!-- 待决策 -->
    <section class="m-card">
      <div class="m-card-head mono">// 待决策（{{ pending.length }}）</div>
      <div v-if="!pending.length" class="m-empty">没有待人工评审的任务</div>
      <div v-for="t in pending" :key="t.id" class="m-item">
        <div class="m-item-top mono">{{ t.id.slice(-8) }} · {{ t.project }} · {{ t.agent_type }}</div>
        <div class="m-prompt">{{ t.prompt }}</div>
        <div class="m-chips">
          <span v-if="t.ai_review?.verdict" class="m-chip"
                :class="t.ai_review.verdict === 'pass' ? 'ok' : 'warn'">
            AI {{ t.ai_review.verdict }} / {{ t.ai_review.risk_level || '-' }}
          </span>
          <span v-if="t.kind === 'probe'" class="m-chip">探针</span>
          <span v-if="t.merge_state && t.merge_state !== 'unknown'" class="m-chip">merge={{ t.merge_state }}</span>
        </div>
        <div v-if="t.warning" class="m-warn">⚠ {{ t.warning }}</div>
        <div class="m-item-actions">
          <button class="m-btn primary" :disabled="busy === t.id" @click="accept(t)">✓ 采纳</button>
          <button class="m-btn danger" :disabled="busy === t.id" @click="toggleReject(t)">✕ 驳回</button>
        </div>
        <div v-if="rejecting === t.id" class="m-reject">
          <textarea v-model="note" rows="2" placeholder="驳回原因（必填）"></textarea>
          <button class="m-btn danger block" :disabled="busy === t.id || !note.trim()" @click="reject(t)">
            确认驳回
          </button>
        </div>
      </div>
    </section>

    <!-- 失败 -->
    <section class="m-card">
      <div class="m-card-head mono">// 失败任务（{{ failed.length }}）</div>
      <div v-if="!failed.length" class="m-empty">无失败任务</div>
      <div v-for="f in failed" :key="f.id" class="m-item">
        <div class="m-item-top mono">{{ f.id.slice(-8) }} · {{ f.project }} · {{ f.agent_type }}</div>
        <div class="m-prompt">{{ f.note || f.prompt }}</div>
        <div class="m-chips">
          <span class="m-chip danger">{{ f.failure_attribution?.exit_class || 'failed' }}</span>
        </div>
      </div>
    </section>

    <footer class="m-foot mono">AFS · 移动轻量视图（审批 / 晨报 / 失败）</footer>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()

const pending = ref([])
const failed = ref([])
const report = ref({ accepted: 0, failed: 0, highRisk: 0, notLanded: 0, pending: 0 })
const loading = ref(false)
const error = ref('')
const pushing = ref(false)
const pushMsg = ref('')
const busy = ref('')
const rejecting = ref('')
const note = ref('')

const clock = computed(() => new Date().toLocaleTimeString('zh-CN', { hour12: false }))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [rep, list, fails] = await Promise.all([
      api.morningReport(),
      api.reviewList(),
      api.listTasks({ state: 'failed', kind: 'biz', limit: 20 }),
    ])
    report.value = {
      accepted: rep['验收']?.accepted ?? 0,
      failed: rep['验收']?.failed ?? 0,
      highRisk: (rep['风险']?.high_risk || []).length,
      notLanded: (rep['风险']?.not_landed || []).length,
      pending: rep['待决策']?.pending_review ?? 0,
    }
    pending.value = list
    failed.value = fails
  } catch (e) {
    error.value = e.response?.data?.message || e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

async function push() {
  pushing.value = true
  pushMsg.value = ''
  try {
    const r = await api.pushMorningReport()
    pushMsg.value = r.sent ? `已推送（通道 ${r.channel}）` : '未配置通知 webhook，未推送'
  } catch (e) {
    pushMsg.value = e.response?.data?.message || e.message || '推送失败'
  } finally {
    pushing.value = false
  }
}

async function accept(t) {
  busy.value = t.id
  try {
    await api.accept({ task_id: t.id, note: '移动端采纳' })
    ElMessage.success('已采纳 ' + t.id.slice(-8))
    await load()
  } finally {
    busy.value = ''
  }
}

function toggleReject(t) {
  rejecting.value = rejecting.value === t.id ? '' : t.id
  note.value = ''
}

async function reject(t) {
  busy.value = t.id
  try {
    await api.reject({ task_id: t.id, note: note.value.trim() })
    ElMessage.success('已驳回 ' + t.id.slice(-8))
    rejecting.value = ''
    note.value = ''
    await load()
  } finally {
    busy.value = ''
  }
}

function goFull() {
  router.push('/dashboard')
}

onMounted(load)
</script>

<style scoped>
.m {
  min-height: 100vh;
  background: var(--bg);
  color: var(--text);
  padding: 14px 14px 28px;
  max-width: 640px;
  margin: 0 auto;
  font-size: 15px;
}
.m-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; margin-bottom: 12px; }
.m-title { font-family: var(--font-display); font-weight: 700; font-size: 18px; letter-spacing: 1px; }
.m-sub { font-size: 11px; color: var(--text-mute); margin-top: 3px; }
.m-head-actions { display: flex; gap: 8px; }
.m-card { background: var(--surface); border: 1px solid var(--line); padding: 12px 14px; margin-bottom: 12px; }
.m-card-head { font-size: 11px; color: var(--accent); letter-spacing: 1px; margin-bottom: 10px; }
.m-kpis { display: grid; grid-template-columns: repeat(5, 1fr); gap: 8px; margin-bottom: 12px; }
.m-kpi { background: var(--bg-deep); border: 1px solid var(--line-soft); padding: 8px 4px; text-align: center; }
.m-kpi b { display: block; font-size: 20px; color: var(--text); }
.m-kpi span { font-size: 11px; color: var(--text-dim); }
.m-item { border-top: 1px solid var(--line-soft); padding: 12px 0; }
.m-item:first-of-type { border-top: none; }
.m-item-top { font-size: 11px; color: var(--text-mute); margin-bottom: 6px; }
.m-prompt { font-size: 14px; line-height: 1.5; color: var(--text); white-space: pre-wrap; word-break: break-word;
  display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; overflow: hidden; }
.m-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.m-chip { font-size: 11px; padding: 2px 7px; border: 1px solid var(--line); color: var(--text-dim); }
.m-chip.ok { color: var(--accent); border-color: var(--accent-deep); }
.m-chip.warn { color: var(--amber); border-color: var(--amber); }
.m-chip.danger { color: var(--danger); border-color: var(--danger); }
.m-warn { margin-top: 8px; font-size: 12px; color: var(--amber); }
.m-item-actions { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 10px; }
.m-reject { margin-top: 8px; display: flex; flex-direction: column; gap: 8px; }
.m-reject textarea {
  width: 100%; background: var(--bg-deep); border: 1px solid var(--line); color: var(--text);
  padding: 8px; font-size: 14px; font-family: var(--font-body); box-sizing: border-box;
}
.m-btn {
  min-height: 44px; padding: 0 14px; font-size: 14px; cursor: pointer;
  border: 1px solid var(--line); background: transparent; color: var(--text); border-radius: var(--radius);
}
.m-btn:disabled { opacity: .5; cursor: not-allowed; }
.m-btn.block { width: 100%; }
.m-btn.primary { background: var(--accent); border-color: var(--accent); color: var(--bg-deep); font-weight: 700; }
.m-btn.danger { border-color: var(--danger); color: var(--danger); }
.m-btn.ghost { min-height: 36px; font-size: 12px; color: var(--text-dim); }
.m-note { margin-top: 8px; font-size: 11px; color: var(--text-dim); }
.m-empty { font-size: 13px; color: var(--text-mute); padding: 8px 0; }
.m-error { font-size: 12px; color: var(--danger); margin-bottom: 10px; }
.m-foot { font-size: 10px; color: var(--text-mute); text-align: center; margin-top: 16px; }
</style>
