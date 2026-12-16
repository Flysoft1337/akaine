import { ref } from 'vue'

const key = 'arclight.recent'
type History = { searched: string[]; visited: string[] }
const empty = (): History => ({ searched: [], visited: [] })
export const recent = ref<History>(empty())
try {
  const saved = JSON.parse(sessionStorage.getItem(key) || 'null')
  if (Array.isArray(saved?.searched) && Array.isArray(saved?.visited)) recent.value = saved
} catch {}

export function remember(group: keyof History, text: string) {
  recent.value[group] = [text, ...recent.value[group].filter(v => v !== text)].slice(0, 5)
  try { sessionStorage.setItem(key, JSON.stringify(recent.value)) } catch {}
}

export function clearRecent() {
  recent.value = empty()
  try { sessionStorage.removeItem(key) } catch {}
}
