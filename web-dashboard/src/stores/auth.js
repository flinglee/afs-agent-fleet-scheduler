import { defineStore } from 'pinia'
import { api } from '../api'

export const useAuthStore = defineStore('auth', {
  state: () => ({
    token: localStorage.getItem('afs_token') || '',
    user: localStorage.getItem('afs_user') || '',
    role: localStorage.getItem('afs_role') || '',
    view: null,
    canExecute: false,
  }),
  getters: {
    // 镜头导航白名单；未加载时用 role 粗分（supervisor 全量，worker 仅 slots）
    navKeys(state) {
      if (state.view?.nav) return state.view.nav
      return state.role === 'supervisor'
        ? ['dashboard','plans','tasks','review','slots','projects','manage']
        : ['slots']
    },
  },
  actions: {
    async login(user, password) {
      const data = await api.login(user, password)
      this.setSession(data)
    },
    setSession(data) {
      this.token = data.token
      this.user = data.user
      this.role = data.role
      localStorage.setItem('afs_token', data.token)
      localStorage.setItem('afs_user', data.user)
      localStorage.setItem('afs_role', data.role)
      this.loadView()
    },
    async loadView() {
      try {
        const ui = await api.configUI()
        this.view = ui.view || null
        this.canExecute = !!ui.can_execute
      } catch (e) { /* 镜头加载失败不影响登录，用 getter 兜底 */ }
    },
    async logout() {
      try { await api.logout() } catch (e) { /* ignore */ }
      this.clear()
    },
    clear() {
      this.token = this.user = this.role = ''
      this.view = null
      this.canExecute = false
      localStorage.removeItem('afs_token')
      localStorage.removeItem('afs_user')
      localStorage.removeItem('afs_role')
    },
  },
})
