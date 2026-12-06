<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title"><span class="idx">02</span>项目管理</h1>
        <div class="page-sub">DISPATCH PROJECT REGISTRY</div>
      </div>
      <button v-if="auth.role==='supervisor'" class="btn-solid" @click="dialog=true">+ 新建项目</button>
    </div>

    <div class="panel">
      <div class="panel-head"><span>REGISTERED PROJECTS</span><span class="cap mono">{{ list.length }} ENTRIES</span></div>
      <table class="ptable">
        <thead><tr><th>NAME</th><th>LOCAL ROOT</th><th>BRANCH</th><th>REPOSITORY</th><th>GITLAB</th><th>SCM</th><th></th></tr></thead>
        <tbody>
          <tr v-for="p in list" :key="p.name">
            <td class="pname mono">{{ p.name }}</td>
            <td class="mono url" :class="{'root-missing':!p.root_path}">{{ p.root_path || '⚠ 未配置（派工会卡住）' }}</td>
            <td class="mono dimcell">{{ p.branch }}</td>
            <td class="mono url">{{ p.git_url }}</td>
            <td><span class="gid mono" :class="{yes:p.gitlab_project_id}">{{ p.gitlab_project_id ? '#'+p.gitlab_project_id : '—' }}</span></td>
            <td>
              <span class="gid mono" :class="{yes:p.scm_token_set}">
                {{ p.scm_provider || '—' }}{{ p.scm_token_set ? ' · '+p.scm_token_hint : '' }}
              </span>
            </td>
            <td><button class="btn-ghost sm" @click="openEdit(p)">EDIT</button></td>
          </tr>
          <tr v-if="!list.length"><td colspan="7" class="empty mono">NO PROJECTS REGISTERED</td></tr>
        </tbody>
      </table>
    </div>

    <el-dialog v-model="dialog" title="新建调度项目" width="520px">
      <el-form :model="form" label-width="130px">
        <el-form-item label="项目名"><el-input v-model="form.name" /></el-form-item>
        <el-form-item label="本地根路径" required><el-input v-model="form.root" placeholder="D:\project\my-app（Runner 所在机器上的 git repo 路径，必填）" /><div class="field-tip">派工前必须配置，否则 Runner 找不到 repo、任务会卡住。路径是 Runner 所在机器的本地路径。</div></el-form-item>
        <el-form-item label="Git 地址"><el-input v-model="form.git_url" placeholder="留空 + 勾选建仓则自动生成" /></el-form-item>
        <el-form-item label="分支"><el-input v-model="form.branch" /></el-form-item>
        <el-form-item label="自动建 GitLab 仓库"><el-switch v-model="form.create_gitlab_repo" /></el-form-item>
        <el-form-item v-if="form.create_gitlab_repo" label="命名空间"><el-input v-model="form.namespace" /></el-form-item>
      </el-form>
      <template #footer><button class="btn-ghost" @click="dialog=false">取消</button><button class="btn-solid" @click="create">确定</button></template>
    </el-dialog>

    <el-dialog v-model="editDlg" title="编辑调度项目" width="560px">
      <el-form label-width="130px">
        <el-form-item label="本地根路径" required><el-input v-model="editForm.root" placeholder="D:\project\my-app" /><div class="field-tip">Runner 所在机器上的 git repo 路径，必须有效，否则派工会卡住。</div></el-form-item>
        <el-form-item label="分支"><el-input v-model="editForm.branch" /></el-form-item>
        <el-form-item label="SCM 平台">
          <el-select v-model="editForm.scm_provider" placeholder="不启用 PR 工作流" style="width:100%">
            <el-option label="GitLab" value="gitlab" />
            <el-option label="GitHub（即将支持）" value="github" disabled />
            <el-option label="Gitee（即将支持）" value="gitee" disabled />
          </el-select>
        </el-form-item>
        <el-form-item label="API 地址"><el-input v-model="editForm.scm_api_base" placeholder="http://127.0.0.1/api/v4（留空用全局默认）" /></el-form-item>
        <el-form-item label="PR 工作流">
          <el-select v-model="editForm.pr_workflow" style="width:100%">
            <el-option label="跟随全局设置" value="inherit" />
            <el-option label="开启：采纳推分支 + 开 MR" value="on" />
            <el-option label="关闭：采纳直接合入主仓" value="off" />
          </el-select>
          <div class="field-tip">开启后设计任务不会自动二次拆解：先合并 MR，再在计划页点「基于设计拆编码」。</div>
        </el-form-item>
        <el-form-item label="访问 Token">
          <el-input v-model="editForm.scm_token" type="password" show-password
                    :placeholder="editForm.scm_token_set ? `已配置（末四位 ${editForm.scm_token_hint||''}），留空不修改` : 'glpat-...（write_repository + api）'" />
          <div class="field-tip">
            仅用于该项目的 clone / push / MR；加密入库，页面不回显明文。
            <span v-if="editForm.scm_token_set"> 已配置末四位 {{ editForm.scm_token_hint || '****' }}。</span>
          </div>
        </el-form-item>
        <el-form-item label=" ">
          <button class="btn-ghost sm" @click.prevent="testScm">测试连接</button>
          <span v-if="scmTest" class="mono scm-test" :class="{ok:scmTest.ok}">{{ scmTest.ok ? '✓ ' : '✕ ' }}{{ scmTest.detail || ('project #'+scmTest.project_id) }}</span>
        </el-form-item>
      </el-form>
      <template #footer><button class="btn-ghost" @click="editDlg=false">取消</button><button class="btn-solid" @click="saveEdit">保存</button></template>
    </el-dialog>
  </div>
</template>
<script setup>
import { ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '../stores/auth'
import { api } from '../api'
const auth = useAuthStore()
const list = ref([]); const dialog = ref(false); const editDlg = ref(false)
const form = ref({ name:'', root:'', git_url:'', branch:'main', create_gitlab_repo:false, namespace:'' })
const editForm = ref({ name:'', root:'', branch:'', scm_provider:'', scm_api_base:'', scm_token:'', scm_token_set:false, scm_token_hint:'', pr_workflow:'inherit' })
const scmTest = ref(null)
async function load() { list.value = await api.listProjects() }
async function create() {
  if (!form.value.root?.trim()) { ElMessage.warning('本地根路径必填，否则派工会卡住'); return }
  await api.initProject({ ...form.value }); dialog.value=false; ElMessage.success('已创建'); load()
}
function openEdit(p){
  scmTest.value = null
  editForm.value = {
    name:p.name, root:p.root_path||'', branch:p.branch||'main',
    scm_provider:p.scm_provider||'', scm_api_base:p.scm_api_base||'', scm_token:'',
    scm_token_set:!!p.scm_token_set, scm_token_hint:p.scm_token_hint||'',
    pr_workflow: p.pr_workflow === true ? 'on' : (p.pr_workflow === false ? 'off' : 'inherit'),
  }
  editDlg.value=true
}
async function saveEdit(){
  if (!editForm.value.root?.trim()) { ElMessage.warning('本地根路径必填'); return }
  await api.updateProject(editForm.value.name, { root_path:editForm.value.root, branch:editForm.value.branch })
  if (editForm.value.scm_provider || editForm.value.pr_workflow !== 'inherit') {
    await api.updateProjectScm(editForm.value.name, {
      provider: editForm.value.scm_provider,
      api_base: editForm.value.scm_api_base,
      token: editForm.value.scm_token,
      pr_workflow: editForm.value.pr_workflow === 'inherit' ? null : editForm.value.pr_workflow === 'on',
    })
  }
  editDlg.value=false; ElMessage.success('已保存'); load()
}
async function testScm(){
  if (editForm.value.scm_token) { ElMessage.info('先保存 token 再测试连接'); return }
  try { scmTest.value = await api.testProjectScm(editForm.value.name) }
  catch(e) { scmTest.value = { ok:false, detail:e.response?.data?.message || e.message } }
}
onMounted(load)
</script>
<style scoped>
.page-head { display:flex; justify-content:space-between; align-items:flex-end; margin-bottom:22px; }
.btn-solid { background:var(--accent); border:1px solid var(--accent); color:var(--bg-deep); font-family:var(--font-display); font-weight:700; font-size:12px; padding:9px 16px; cursor:pointer; border-radius:var(--radius); }
.btn-ghost { background:transparent; border:1px solid var(--line); color:var(--text-dim); font-family:var(--font-data); font-size:11px; padding:8px 12px; cursor:pointer; border-radius:var(--radius); margin-right:8px; }
.ptable { width:100%; border-collapse:collapse; font-size:12px; }
.ptable th { text-align:left; font-family:var(--font-data); font-size:10px; letter-spacing:1px; color:var(--text-mute); padding:12px 16px; border-bottom:1px solid var(--line); font-weight:500; }
.ptable td { padding:14px 16px; border-bottom:1px solid var(--line-soft); }
.ptable tbody tr:hover { background:var(--surface-2); }
.pname { color:var(--accent); font-weight:600; }
.scm-test { font-size:11px; margin-left:10px; color:var(--danger); }
.scm-test.ok { color:var(--ok, #4caf7d); }
.dimcell { color:var(--text-dim); }
.url { color:var(--text-dim); font-size:11px; }
.gid { color:var(--text-mute); }.gid.yes { color:var(--accent); }
.empty { text-align:center; color:var(--text-mute); padding:40px; }
.root-missing { color:var(--danger); }
.field-tip { font-size:10px; color:var(--text-mute); margin-top:5px; line-height:1.5; }
.btn-ghost.sm { font-size:10px; padding:4px 8px; }
</style>
