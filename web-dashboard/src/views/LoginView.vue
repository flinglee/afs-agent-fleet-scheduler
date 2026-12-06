<template>
  <div class="login-stage">
    <div class="login-grid"></div>
    <div class="login-left">
      <div class="login-brandline mono">AFS / CONTROL PLANE / v1.0</div>
      <h1 class="login-headline">AGENT<br /><span>FLEET</span><br />SCHEDULER</h1>
      <div class="login-meta mono">
        <div><span class="k">ARCH</span> .40 CONTROL / DEV RUNNERS</div>
        <div><span class="k">MODE</span> PULL-BASED ORCHESTRATION</div>
        <div><span class="k">AUTH</span> RESTRICTED ACCESS</div>
      </div>
      <div class="login-deco"><span></span><span></span><span></span><span></span></div>
    </div>
    <div class="login-right">
      <div class="login-box panel">
        <div class="panel-head"><span>OPERATOR SIGN-IN</span><span class="cap mono">SEC-01</span></div>
        <div class="login-body">
          <div class="field-label mono">// USERNAME</div>
          <el-input v-model="user" size="large" placeholder="operator id" />
          <div class="field-label mono">// PASSWORD</div>
          <el-input v-model="password" type="password" size="large" placeholder="credentials" show-password @keyup.enter="onSubmit" />
          <button class="signin" :disabled="loading" @click="onSubmit">
            <span>{{ loading ? 'AUTHENTICATING…' : 'ACCESS CONSOLE' }}</span>
            <span class="signin-arrow">→</span>
          </button>
          <div class="login-foot mono">AUTHORIZED PERSONNEL ONLY · SESSION 8H</div>
        </div>
      </div>
    </div>
  </div>
</template>
<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
const auth = useAuthStore(); const router = useRouter()
const user = ref('admin'); const password = ref(''); const loading = ref(false)
async function onSubmit() {
  loading.value = true
  try {
    await auth.login(user.value, password.value)
    // supervisor 落在老板视图，worker 落在工位总览（与路由守卫口径一致）
    router.push(auth.role === 'supervisor' ? '/dashboard' : '/slots')
  } finally { loading.value = false }
}
</script>
<style scoped>
.login-stage { min-height: 100vh; display: grid; grid-template-columns: 1.1fr .9fr; position: relative; overflow: hidden; }
.login-grid { position: absolute; inset: 0; background-image: linear-gradient(var(--line-soft) 1px, transparent 1px), linear-gradient(90deg, var(--line-soft) 1px, transparent 1px); background-size: 40px 40px; opacity: .5; pointer-events: none; }
.login-left { position: relative; padding: 9vh 6vw; display: flex; flex-direction: column; justify-content: center; border-right: 1px solid var(--line); background: radial-gradient(circle at 30% 70%, var(--accent-glow), transparent 55%); }
.login-brandline { font-size: 11px; letter-spacing: 3px; color: var(--accent); margin-bottom: 26px; }
.login-headline { font-family: var(--font-display); font-weight: 700; font-size: clamp(46px, 6.4vw, 88px); line-height: .92; letter-spacing: -3px; margin: 0 0 34px; color: var(--text); }
.login-headline span { color: var(--accent); }
.login-meta { font-size: 11px; color: var(--text-dim); line-height: 2; letter-spacing: .5px; }
.login-meta .k { color: var(--text-mute); display: inline-block; width: 46px; }
.login-deco { display: flex; gap: 6px; margin-top: 40px; }
.login-deco span { width: 34px; height: 4px; background: var(--line); }
.login-deco span:first-child { background: var(--accent); }
.login-right { position: relative; display: grid; place-items: center; padding: 40px; }
.login-box { width: 100%; max-width: 380px; }
.login-body { padding: 26px 26px 22px; display: flex; flex-direction: column; gap: 12px; }
.field-label { font-size: 10px; color: var(--text-mute); letter-spacing: 1px; margin-top: 6px; }
.signin { margin-top: 14px; height: 48px; border: 1px solid var(--accent); background: var(--accent); color: var(--bg-deep); font-family: var(--font-display); font-weight: 700; font-size: 13px; letter-spacing: 1.5px; cursor: pointer; display: flex; align-items: center; justify-content: space-between; padding: 0 18px; transition: all .18s; }
.signin:hover:not(:disabled) { background: transparent; color: var(--accent); }
.signin:disabled { opacity: .6; cursor: wait; }
.signin-arrow { font-size: 18px; }
.login-foot { margin-top: 8px; font-size: 9px; color: var(--text-mute); letter-spacing: .8px; text-align: center; }
@media (max-width: 860px) { .login-stage { grid-template-columns: 1fr; } .login-left { display: none; } }
</style>
