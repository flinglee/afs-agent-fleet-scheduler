import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from './stores/auth'

const routes = [
  { path: '/login', name: 'login', component: () => import('./views/LoginView.vue') },
  { path: '/', redirect: '/dashboard' },
  { path: '/dashboard', name: 'dashboard', component: () => import('./views/DashboardView.vue'), meta: { supervisor: true } },
  { path: '/slots', name: 'slots', component: () => import('./views/SlotsView.vue') },
  { path: '/projects', name: 'projects', component: () => import('./views/ProjectsView.vue') },
  { path: '/tasks/new', name: 'task-new', component: () => import('./views/TaskCreateView.vue'), meta: { supervisor: true } },
  { path: '/tasks/:id', name: 'task-detail', component: () => import('./views/TaskDetailView.vue') },
  { path: '/review', name: 'review', component: () => import('./views/ReviewView.vue') },
  { path: '/plans', name: 'plans', component: () => import('./views/PlansView.vue'), meta: { supervisor: true } },
  { path: '/plans/:id', name: 'plan-detail', component: () => import('./views/PlanDetailView.vue'), meta: { supervisor: true } },
  { path: '/manage', name: 'manage', component: () => import('./views/ManageView.vue'), meta: { supervisor: true } },
  // 移动轻量审批视图：独立全屏布局（不带左侧导航），手机浏览器直接打开
  { path: '/m', name: 'mobile', component: () => import('./views/MobileView.vue'), meta: { supervisor: true, bare: true } },
]

const router = createRouter({ history: createWebHistory(), routes })

router.beforeEach((to) => {
  const auth = useAuthStore()
  if (to.name !== 'login' && !auth.token) return { name: 'login' }
  if (to.name === 'login' && auth.token) {
    return { name: auth.role === 'supervisor' ? 'dashboard' : (auth.navKeys[0] === 'slots' ? 'slots' : 'dashboard') }
  }
  // 镜头可见性：导航白名单不含的页面禁止进入（执行权限仍由后端校验）
  if (to.name !== 'login' && !to.meta.bare && auth.view?.nav && !auth.navKeys.includes(to.path.split('/')[1])) {
    return { name: auth.navKeys[0] === 'slots' ? 'slots' : 'dashboard' }
  }
  if (to.meta.supervisor && auth.role !== 'supervisor') return { name: 'slots' }
})

export default router
