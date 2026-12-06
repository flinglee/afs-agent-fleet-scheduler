<template>
  <div>
    <div class="page-head stagger">
      <div>
        <h1 class="page-title"><span class="idx">00</span>老板视图</h1>
        <div class="page-sub">EXECUTIVE OVERVIEW / 一页看全局</div>
      </div>
      <div class="head-actions">
        <span class="mono dim">数据来自全部任务 · 成本以 agent 用量与执行时长代理</span>
        <button class="btn-ghost" @click="load">↻ REFRESH</button>
      </div>
    </div>

    <div v-if="loading" class="empty mono">LOADING…</div>
    <template v-else-if="data">
      <!-- 核心指标 -->
      <div class="kpi-row stagger">
        <div class="kpi-cell primary">
          <div class="kpi-num mono">{{ data.completion_pct }}<small>%</small></div>
          <div class="kpi-label mono">任务完成率</div>
          <div class="kpi-foot mono">采纳 {{ data.accepted }} / 已执行 {{ executed }}</div>
        </div>
        <div class="kpi-cell">
          <div class="kpi-num mono">{{ data.total }}</div>
          <div class="kpi-label mono">任务总数</div>
          <div class="kpi-foot mono">全部状态累计</div>
        </div>
        <div class="kpi-cell">
          <div class="kpi-num mono">{{ data.execution_hours }}<small>h</small></div>
          <div class="kpi-label mono">累计执行时长</div>
          <div class="kpi-foot mono">agent 工时代理指标</div>
        </div>
        <div class="kpi-cell" :class="{ alarm: data.blockers.stalled || data.blockers.failed }">
          <div class="kpi-num mono">{{ blockerTotal }}</div>
          <div class="kpi-label mono">卡点</div>
          <div class="kpi-foot mono">僵死 / 待审 / 失败</div>
        </div>
        <div class="kpi-cell" :class="{ alarm: data.baseline?.not_landed || data.baseline?.unknown }">
          <div class="kpi-num mono">{{ (data.baseline?.not_landed ?? 0) + (data.baseline?.unknown ?? 0) }}</div>
          <div class="kpi-label mono">accepted 未落地</div>
          <div class="kpi-foot mono">待落地 {{ data.baseline?.not_landed ?? 0 }} · 无记录 {{ data.baseline?.unknown ?? 0 }} · 已合并 {{ data.baseline?.merged ?? 0 }}/{{ data.baseline?.accepted ?? 0 }}</div>
        </div>
        <div class="kpi-cell" :class="{ alarm: (data.ai_coverage?.pct ?? 100) < 100 }">
          <div class="kpi-num mono">{{ data.ai_coverage?.pct ?? 0 }}<small>%</small></div>
          <div class="kpi-label mono">业务 AI 评审覆盖</div>
          <div class="kpi-foot mono">{{ data.ai_coverage?.with_verdict ?? 0 }} / {{ data.ai_coverage?.biz_total ?? 0 }} 有 verdict</div>
        </div>
      </div>

      <!-- 卡点 -->
      <div class="panel stagger">
        <div class="panel-head"><span class="mono">⚠ BLOCKERS / 卡点</span></div>
        <div class="blocker-grid">
          <div class="blocker-cell" :class="{ alarm: data.blockers.stalled }">
            <div class="b-num mono">{{ data.blockers.stalled }}</div>
            <div class="b-label mono">僵死任务</div>
            <div class="b-hint">租约已过期仍在 running</div>
          </div>
          <div class="blocker-cell">
            <div class="b-num mono">{{ data.blockers.pending_review }}</div>
            <div class="b-label mono">待审任务</div>
            <div class="b-hint">等人在评审页拍板</div>
          </div>
          <div class="blocker-cell" :class="{ alarm: data.blockers.failed }">
            <div class="b-num mono">{{ data.blockers.failed }}</div>
            <div class="b-label mono">失败任务</div>
            <div class="b-hint">执行失败待处理</div>
          </div>
        </div>
        <div v-if="data.blockers.stalled_ids.length" class="stalled mono">
          僵死 ID：{{ data.blockers.stalled_ids.join(' · ') }}
        </div>
        <div v-if="data.baseline?.not_landed_ids?.length" class="stalled mono">
          未落地 ID：{{ data.baseline.not_landed_ids.join(' · ') }}
        </div>
        <div v-if="data.baseline?.unknown_ids?.length" class="stalled mono">
          无合并记录 ID：{{ data.baseline.unknown_ids.join(' · ') }}
        </div>
      </div>

      <!-- 探针与治理口径 -->
      <div class="panel stagger">
        <div class="panel-head"><span class="mono">◈ GOVERNANCE / 探针与治理</span></div>
        <div class="blocker-grid">
          <div class="blocker-cell">
            <div class="b-num mono">{{ data.probe?.total ?? 0 }}</div>
            <div class="b-label">探针任务</div>
            <div class="b-hint">不计入完成率，跑完自动 cancelled</div>
          </div>
          <div class="blocker-cell" :class="{ alarm: (data.failed_attribution_pct ?? 100) < 100 }">
            <div class="b-num mono">{{ data.failed_attribution_pct ?? 0 }}<small>%</small></div>
            <div class="b-label">失败归因可见率</div>
            <div class="b-hint">failed 任务带 exit_class 与 stderr 尾</div>
          </div>
          <div class="blocker-cell" :class="{ alarm: (data.audit?.noise_24h ?? 0) > 0 || data.audit?.per_task_alarm }">
            <div class="b-num mono">{{ data.audit?.noise_24h ?? 0 }}<small> / {{ data.audit?.per_task_avg ?? 0 }}</small></div>
            <div class="b-label">审计噪音 / 每任务条数</div>
            <div class="b-hint">近 24h：runner.* 目标 0；每任务 &gt;8 视为膨胀</div>
          </div>
        </div>
      </div>

      <div class="two-col stagger">
        <!-- agent 用量 -->
        <div class="panel">
          <div class="panel-head"><span class="mono">◈ AGENT MIX / 用量分布</span></div>
          <div v-for="(n, a) in data.by_agent" :key="a" class="bar-row">
            <span class="bar-label mono">{{ a }}</span>
            <div class="bar-track"><div class="bar-fill" :style="{ width: pct(n) }"></div></div>
            <span class="bar-num mono">{{ n }}</span>
          </div>
          <div v-if="!Object.keys(data.by_agent).length" class="empty mono">NO DATA</div>
        </div>

        <!-- 状态分布 -->
        <div class="panel">
          <div class="panel-head"><span class="mono">▦ PIPELINE / 状态分布</span></div>
          <div v-for="(n, s) in data.by_state" :key="s" class="bar-row">
            <span class="bar-label mono">{{ s }}</span>
            <div class="bar-track"><div class="bar-fill alt" :style="{ width: pct(n) }"></div></div>
            <span class="bar-num mono">{{ n }}</span>
          </div>
          <div v-if="!Object.keys(data.by_state).length" class="empty mono">NO DATA</div>
        </div>
      </div>

      <!-- 成本 / 用量（P2-8） -->
      <div class="panel stagger">
        <div class="panel-head"><span class="mono">◈ COST / 用量与成本代理</span>
          <span class="mono dim">{{ data.cost?.total_hours ?? 0 }} agent·h</span></div>
        <div class="cost-grid">
          <div class="cost-col">
            <div class="cost-title mono">按计划（Top 10）</div>
            <div v-for="p in (data.cost?.by_plan || []).slice(0,10)" :key="p.plan_id" class="cost-row">
              <span class="cost-name mono" :title="p.plan_id">{{ p.title }}</span>
              <span class="cost-bar"><b :style="{width: costPct(p.hours)}"></b></span>
              <span class="cost-num mono">{{ p.hours }}h · {{ p.accepted }}/{{ p.tasks }}</span>
            </div>
            <div v-if="!(data.cost?.by_plan || []).length" class="empty mono">NO PLAN DATA</div>
          </div>
          <div class="cost-col">
            <div class="cost-title mono">按 agent</div>
            <div v-for="a in (data.cost?.by_agent || [])" :key="a.agent" class="cost-row">
              <span class="cost-name mono">{{ a.agent }}</span>
              <span class="cost-bar"><b :style="{width: costPct(a.hours)}"></b></span>
              <span class="cost-num mono">{{ a.hours }}h · {{ a.tasks }}</span>
            </div>
            <div v-if="!(data.cost?.by_agent || []).length" class="empty mono">NO AGENT DATA</div>
          </div>
        </div>
        <div class="cost-note mono">{{ data.cost?.note }}</div>
      </div>

      <!-- 趋势 -->
      <div class="panel stagger">
        <div class="panel-head"><span class="mono">▤ TREND / 近 7 天新建任务</span></div>
        <div class="trend">
          <div v-for="d in data.trend" :key="d.date" class="trend-col">
            <div class="trend-val mono">{{ d.created }}</div>
            <div class="trend-bar" :style="{ height: trendH(d.created) }"></div>
            <div class="trend-date mono">{{ d.date.slice(5) }}</div>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'

const data = ref(null)
const loading = ref(true)

async function load() {
  loading.value = true
  try { data.value = await api.dashboardOverview() }
  finally { loading.value = false }
}
onMounted(load)

const executed = computed(() => {
  if (!data.value) return 0
  const s = data.value.by_state || {}
  return Object.entries(s).reduce((n, [k, v]) =>
    n + (k === 'planned' || k === 'cancelled' ? 0 : v), 0)
})
const blockerTotal = computed(() => {
  if (!data.value) return 0
  const b = data.value.blockers
  return b.stalled + b.pending_review + b.failed
})
function pct(n) {
  const max = data.value ? Math.max(1, ...Object.values(data.value.by_agent || {}), ...Object.values(data.value.by_state || {})) : 1
  return Math.round(n / max * 100) + '%'
}
function trendH(n) {
  const max = data.value ? Math.max(1, ...data.value.trend.map(d => d.created)) : 1
  return Math.max(4, Math.round(n / max * 90)) + 'px'
}
function costPct(h) {
  const all = [...(data.value?.cost?.by_plan || []), ...(data.value?.cost?.by_agent || [])]
  const max = Math.max(1, ...all.map(x => x.hours || 0))
  return Math.max(2, Math.round((h || 0) / max * 100)) + '%'
}
</script>

<style scoped>
.page-head { display:flex; align-items:flex-end; justify-content:space-between; margin-bottom:22px; }
.page-title { font-family:var(--font-display); font-size:26px; letter-spacing:1px; margin:0; }
.page-title .idx { color:var(--accent); font-size:13px; margin-right:10px; }
.page-sub { font-family:var(--font-data); font-size:10px; color:var(--text-dim); letter-spacing:1.5px; margin-top:6px; }
.head-actions { display:flex; align-items:center; gap:12px; }
.btn-ghost { background:transparent; border:1px solid var(--line); color:var(--text-dim); padding:7px 12px; cursor:pointer; font-family:var(--font-data); font-size:11px; }
.btn-ghost:hover { color:var(--accent); border-color:var(--accent-deep); }
.dim { color:var(--text-dim); font-size:11px; }
.mono { font-family:var(--font-data); }
.empty { padding:40px; text-align:center; color:var(--text-mute); }

.kpi-row { display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:14px; margin-bottom:18px; }
.kpi-cell { background:var(--surface); border:1px solid var(--line); padding:18px 20px; }
.kpi-cell.primary { border-color:var(--accent-deep); background:linear-gradient(135deg,var(--surface-2),var(--surface)); }
.kpi-cell.alarm { border-color:var(--danger); }
.kpi-num { font-size:34px; font-weight:700; color:var(--text); line-height:1; }
.kpi-cell.primary .kpi-num { color:var(--accent); }
.kpi-cell.alarm .kpi-num { color:var(--danger); }
.kpi-num small { font-size:16px; margin-left:2px; }
.kpi-label { font-size:11px; color:var(--text-dim); letter-spacing:1px; margin-top:10px; }
.kpi-foot { font-size:10px; color:var(--text-mute); margin-top:6px; }

.panel { background:var(--surface); border:1px solid var(--line); margin-bottom:18px; }
.panel-head { padding:12px 18px; border-bottom:1px solid var(--line); font-size:11px; color:var(--text-dim); letter-spacing:1px; }
.two-col { display:grid; grid-template-columns:1fr 1fr; gap:18px; }
.blocker-grid { display:grid; grid-template-columns:repeat(3,1fr); }
.cost-grid { display:grid; grid-template-columns:1fr 1fr; gap:20px; padding:16px 18px; }
.cost-title { font-size:10px; color:var(--accent); letter-spacing:1px; margin-bottom:10px; }
.cost-row { display:grid; grid-template-columns:150px 1fr 110px; gap:10px; align-items:center; padding:4px 0; font-size:11px; }
.cost-name { color:var(--text-dim); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.cost-bar { height:6px; background:var(--surface-3); }
.cost-bar b { display:block; height:100%; background:var(--accent); }
.cost-num { color:var(--text-mute); text-align:right; font-size:10px; }
.cost-note { padding:0 18px 14px; font-size:10px; color:var(--text-mute); }
@media(max-width:900px){ .cost-grid{ grid-template-columns:1fr; } }
.blocker-cell { padding:18px; text-align:center; border-right:1px solid var(--line); }
.blocker-cell:last-child { border-right:none; }
.blocker-cell.alarm .b-num { color:var(--danger); }
.b-num { font-size:28px; font-weight:700; color:var(--text); }
.b-label { font-size:11px; color:var(--text-dim); margin-top:6px; }
.b-hint { font-size:10px; color:var(--text-mute); margin-top:4px; font-family:var(--font-body); }
.stalled { padding:10px 18px; border-top:1px solid var(--line); font-size:10px; color:var(--danger); word-break:break-all; }

.bar-row { display:flex; align-items:center; gap:10px; padding:8px 18px; }
.bar-label { width:120px; font-size:11px; color:var(--text-dim); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.bar-track { flex:1; height:8px; background:var(--bg-deep); }
.bar-fill { height:100%; background:var(--accent); }
.bar-fill.alt { background:var(--accent-deep); }
.bar-num { width:36px; text-align:right; font-size:11px; color:var(--text); }

.trend { display:flex; align-items:flex-end; gap:12px; padding:18px; height:150px; }
.trend-col { flex:1; display:flex; flex-direction:column; align-items:center; justify-content:flex-end; height:100%; }
.trend-val { font-size:11px; color:var(--accent); margin-bottom:4px; }
.trend-bar { width:60%; max-width:46px; background:var(--accent-deep); min-height:4px; }
.trend-date { font-size:10px; color:var(--text-mute); margin-top:6px; }
</style>
