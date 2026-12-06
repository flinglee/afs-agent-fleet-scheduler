import axios from 'axios'
import { ElMessage } from 'element-plus'

const http = axios.create({ baseURL: '/api', timeout: 20000 })

http.interceptors.request.use((cfg) => {
  const token = localStorage.getItem('afs_token')
  if (token) cfg.headers.Authorization = `Bearer ${token}`
  return cfg
})

http.interceptors.response.use(
  (res) => res.data,
  (err) => {
    if (err.response?.status === 401) {
      localStorage.removeItem('afs_token')
      if (location.hash !== '#/login') location.href = '/login'
    }
    ElMessage.error(err.response?.data?.message || err.message || '请求失败')
    return Promise.reject(err)
  },
)

export const api = {
  login: (user, password) => http.post('/auth/login', { user, password }),
  logout: () => http.post('/auth/logout'),
  me: () => http.get('/auth/me'),
  dashboardOverview: () => http.get('/dashboard/overview'),
  morningReport: () => http.get('/dashboard/morning-report'),
  pushMorningReport: () => http.post('/dashboard/morning-report/push'),
  listProjects: () => http.get('/project/list'),
  initProject: (data) => http.post('/project/init', data),
  listSlots: () => http.get('/slot/list'),
  listTasks: (params) => http.get('/task/list', { params }),
  releaseLock: (slot_id) => http.post('/slot/release-lock', { slot_id }),
  createSlot: (data) => http.post('/slot/create', data),
  parseSlotText: (text) => http.post('/slot/parse-text', { text }),
  renameSlot: (id, label) => http.put(`/slot/${id}/rename`, { label }),
  setSlotEnabled: (id, enabled) => http.put(`/slot/${id}/enabled`, { enabled }),
  deleteSlot: (id) => http.delete(`/slot/${id}`),
  // 管理 CRUD
  listRunners: () => http.get('/runner/list'),
  revokeRunner: (id) => http.post(`/runner/${id}/revoke`),
  restoreRunner: (id) => http.post(`/runner/${id}/restore`),
  renameRunner: (id, label) => http.put(`/runner/${id}/rename`, { label }),
  deleteRunner: (id) => http.delete(`/runner/${id}`),
  purgeRunners: (minutes = 5) => http.post('/runner/purge-offline', { older_than_minutes: minutes }),
  updateProject: (name, data) => http.put(`/project/${name}`, data),
  updateProjectScm: (name, data) => http.put(`/project/${name}/scm`, data),
  testProjectScm: (name) => http.post(`/project/${name}/scm/test`),
  deleteProject: (name) => http.delete(`/project/${name}`),
  deleteTask: (id) => http.delete(`/task/${id}`),
  dispatchEpics: () => http.post('/integration/openproject/dispatch-epics', {}, { timeout: 120000 }),
  reviewReport: (id) => http.get(`/review/report/${id}`),
  reviewLogs: (id) => http.get(`/review/logs/${id}`),
  retryMerge: (id) => http.post(`/review/retry-merge/${id}`),
  fanoutGroups: () => http.get('/review/fanout'),
  fanoutDetail: (group) => http.get(`/review/fanout/${group}`),
  fanoutAccept: (group, task_id, note) => http.post(`/review/fanout/${group}/accept`, { task_id, note }),
  plainSummary: (id) => http.get(`/review/plain-summary/${id}`),
  updateAcceptance: (id, acceptance) => http.put(`/review/acceptance/${id}`, { acceptance }),
  reviewDeliverables: (id) => http.get(`/review/deliverables/${id}`),
  deletePlan: (id) => http.delete(`/plan/${id}`),
  listAgents: () => http.get('/agents'),
  configUI: () => http.get('/config/ui'),
  submitTask: (data) => http.post('/task/submit', data),
  getTask: (id) => http.get(`/task/${id}`),
  cancelTask: (id) => http.post(`/task/${id}/cancel`),
  steerTask: (id, note) => http.post(`/task/${id}/steer`, { note }),
  taskLogs: (id, tail = 100) => http.get(`/task/${id}/logs`, { params: { tail } }),
  reviewList: () => http.get('/review/list'),
  accept: (data) => http.post('/review/accept', data),
  reject: (data) => http.post('/review/reject', data),
  memoryStatus: () => http.get('/memory/status'),
  // v1.1 FR-14：三级分工
  listPlans: () => http.get('/plan/list'),
  // 拆解要调 LLM 网关，可能几十秒；单独设长超时，避免前端 20s 误报超时
  createGoal: (data) => http.post('/plan/goals', data, { timeout: 300000 }),
  getPlan: (id) => http.get(`/plan/${id}`),
  updatePlanTask: (planId, taskId, data) => http.put(`/plan/${planId}/task/${taskId}`, data),
  deletePlanTask: (planId, taskId) => http.delete(`/plan/${planId}/task/${taskId}`),
  dispatchPlan: (id, data = {}) => http.post(`/plan/${id}/dispatch`, data),
  decomposeCode: (id) => http.post(`/plan/${id}/decompose-code`, {}, { timeout: 300000 }),
  abortPlan: (id, reason) => http.post(`/plan/${id}/abort`, { reason }),
  planSummary: (id) => http.get(`/plan/${id}/summary`),
  aiReviewList: () => http.get('/review-ai/list'),
  runAiReview: (task_id) => http.post('/review-ai/run', { task_id }),
  overrideAiReview: (data) => http.post('/review-ai/override', data),
}

export const eventUrl = '/api/stream/events'

// 本机 Runner agent 服务（浏览器与 Runner 同机，直连 127.0.0.1:8050，不经控制面）
export const localAgent = axios.create({ baseURL: 'http://127.0.0.1:8050', timeout: 30000 })

