import { defineStore } from 'pinia'
import { api, eventUrl } from '../api'

export const useSlotsStore = defineStore('slots', {
  state: () => ({ list: [], connected: false, es: null }),
  actions: {
    async load() {
      this.list = await api.listSlots()
    },
    applyEvent(e) {
      if (e.type === 'snapshot' || e.type === 'slot.updated') {
        const incoming = e.type === 'snapshot' ? (e.payload?.slots || []) : [e]
        for (const item of incoming) {
          const idx = this.list.findIndex((s) => s.slot_id === item.slot_id)
          if (idx < 0) continue
          const merged = { ...this.list[idx], ...item, ...(item.payload || {}) }
          // 快照若没带心跳信息（老后端/静态快照），保留 API 已拿到的在线状态，别覆盖成离线
          if (!item.runner_last_seen && this.list[idx].runner_last_seen) {
            merged.runner_online = this.list[idx].runner_online
            merged.runner_last_seen = this.list[idx].runner_last_seen
            merged.agent_status = this.list[idx].agent_status
            merged.runner_id = this.list[idx].runner_id
          }
          this.list[idx] = merged
        }
        if (e.type === 'snapshot' && !this.list.length) this.list = incoming
      }
    },
    connectSSE(token) {
      if (this.es) return
      const url = `${eventUrl}?token=${encodeURIComponent(token)}`
      const es = new EventSource(url, { withCredentials: true })
      es.onopen = () => { this.connected = true }
      es.onmessage = (ev) => {
        try { this.applyEvent(JSON.parse(ev.data)) } catch (e) { /* ignore */ }
      }
      const types = ['snapshot', 'slot.updated', 'task.updated', 'review.updated']
      types.forEach((t) => es.addEventListener(t, (ev) => {
        try { this.applyEvent({ type: t, ...JSON.parse(ev.data), payload: JSON.parse(ev.data).payload || {} }) } catch (e) { /* ignore */ }
      }))
      es.onerror = () => {
        this.connected = false
        es.close()
        this.es = null
        setTimeout(() => this.connectSSE(token), 3000)
      }
      this.es = es
    },
    disconnect() {
      if (this.es) { this.es.close(); this.es = null }
      this.connected = false
    },
  },
})
