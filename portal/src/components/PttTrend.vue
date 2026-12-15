<script setup lang="ts">
import { computed, ref } from 'vue'
import type { PlayerDetailedStats } from '../api'

const props = defineProps<{ history: PlayerDetailedStats['ptt_history']; hidden: boolean }>()
const selected = ref<number | null>(null)
const day = 86400
const dateFormat = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})
const date = (time: number) => dateFormat.format(time * 1000)

const chart = computed(() => {
  const rows = props.history
  if (props.hidden || !rows.length) return null
  const first = rows[0]
  const last = rows[rows.length - 1]
  const duration = last.time - first.time
  const values = rows.map(row => Math.round(row.ptt * 1000))
  const low = Math.min(...values)
  const high = Math.max(...values)
  // Use integer thousandths so even the smallest recorded change is visible.
  const rough = Math.max(1, (high - low) / 4)
  const unit = 10 ** Math.floor(Math.log10(rough))
  const step = [1, 2, 5, 10].find(n => n * unit >= rough)! * unit
  const base = Math.max(0, Math.floor(low / step) * step - (low === high ? step * 2 : 0))
  const count = Math.max(4, Math.ceil((high - base) / step))
  const ticks = Array.from({ length: count + 1 }, (_, i) => ({
    y: 100 - i * 100 / count, label: ((base + step * i) / 1000).toFixed(3),
  }))
  const points = rows.map((row, i) => ({
    x: duration ? (row.time - first.time) * 100 / duration : 50,
    y: 100 - (values[i] - base) * 100 / (step * count),
    label: date(row.time),
    value: row.ptt.toFixed(3),
  }))
  const days = Math.round(duration / day)
  const intervals = Math.min(4, days)
  const dates = Array.from({ length: intervals + 1 }, (_, i) => {
    const offset = intervals ? Math.round(days * i / intervals) : 0
    return {
      x: days ? offset * 100 / days : 50,
      label: date(first.time + offset * day).slice(5).replace('-', '/'),
    }
  })
  const delta = values[values.length - 1] - values[0]
  return {
    ticks, dates, points, delta,
    line: points.map(p => [p.x, p.y].join(',')).join(' '),
    change: (delta > 0 ? '+' : '') + (delta / 1000).toFixed(3),
  }
})

const index = computed(() => selected.value ?? props.history.length - 1)
const current = computed(() => chart.value?.points[index.value])

function pick(event: PointerEvent) {
  const points = chart.value?.points
  if (!points) return
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const x = (event.clientX - rect.left) * 100 / rect.width
  selected.value = points.reduce((best, p, i) =>
    Math.abs(p.x - x) < Math.abs(points[best].x - x) ? i : best, 0)
}
</script>

<template>
  <section class="trend num">
    <div class="heading">
      <h3>PTT 成长趋势</h3>
      <span v-if="chart && history.length > 1" class="summary">
        {{ chart.points[0].value }} → {{ chart.points[history.length - 1].value }}
        <b :class="{ up: chart.delta > 0, down: chart.delta < 0 }">{{ chart.change }}</b>
      </span>
    </div>
    <p v-if="hidden">玩家已隐藏 PTT 趋势。</p>
    <p v-else-if="!chart || !current">还没有 PTT 记录，上传成绩后会按天记录。</p>
    <template v-else>
      <div class="detail">
        <span>{{ current.label }} <strong>PTT {{ current.value }}</strong></span>
        <span>{{ history.length === 1 ? '仅有一天记录' : '最近 ' + history.length + ' 条日记录' }}</span>
      </div>
      <div
        class="plot" role="slider" aria-label="查看每日 PTT" tabindex="0"
        :aria-valuemin="1" :aria-valuemax="history.length" :aria-valuenow="index + 1"
        :aria-valuetext="current.label + ' PTT ' + current.value"
        @pointerdown="pick" @pointermove="pick"
        @keydown.left.prevent="selected = Math.max(0, index - 1)"
        @keydown.right.prevent="selected = Math.min(history.length - 1, index + 1)"
        @keydown.home.prevent="selected = 0" @keydown.end.prevent="selected = history.length - 1"
      >
        <div v-for="tick in chart.ticks" :key="tick.label" class="gridline" :style="{ top: tick.y + '%' }">
          <span>{{ tick.label }}</span>
        </div>
        <time v-for="tick in chart.dates" :key="tick.x" class="date" :style="{ left: tick.x + '%' }">
          {{ tick.label }}
        </time>
        <svg v-if="history.length > 1" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <defs>
            <linearGradient id="ptt-fill" x2="0" y2="1" gradientUnits="objectBoundingBox">
              <stop stop-color="#38bdf8" stop-opacity=".26" />
              <stop offset="1" stop-color="#38bdf8" stop-opacity=".01" />
            </linearGradient>
          </defs>
          <polygon :points="'0,100 ' + chart.line + ' 100,100'" fill="url(#ptt-fill)" />
          <polyline :points="chart.line" fill="none" stroke="#7dd3fc" stroke-width="2.8"
            stroke-linejoin="round" vector-effect="non-scaling-stroke" />
        </svg>
        <div class="guide" :style="{ left: current.x + '%' }"></div>
        <span v-for="(p, i) in chart.points" :key="i" class="dot"
          :class="{ selected: i === index, dense: history.length > 16 }"
          :style="{ left: p.x + '%', top: p.y + '%' }"></span>
      </div>
    </template>
  </section>
</template>

<style scoped>
.trend { color:#eef1ff;min-width: 0; padding: 18px; background: #171f38; border-radius: 12px; border: 1px solid var(--border); }
.heading, .detail, .summary { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.heading, .detail { justify-content: space-between; }
h3 { margin: 0; }
.summary { font-weight: 600; }
.summary b { padding: 2px 9px; border-radius: 6px; background: #ffffff0d; font-size: 14px; }
.up { color: #5fe4bb; }
.down { color: #fda4af; }
.detail, p { color: #b1bfdf; margin: 10px 0 0; font-size: 14px; }
strong { color: #93dcff; margin-left: 6px; }
.plot { margin: 26px 20px 32px 52px; height: 180px; position: relative; cursor: crosshair; touch-action: pan-y; }
.plot:focus-visible { outline: 2px solid var(--accent); outline-offset: 8px; }
.plot > * { position: absolute; pointer-events: none; }
.gridline { width: 100%; border-top: 1px dashed #a6c1ff3d; }
.gridline span, .date { color: #bfcaea; font-size: 12px; white-space: nowrap; }
.gridline span { position: absolute; right: calc(100% + 10px); transform: translateY(-52%); }
.date { top: calc(100% + 12px); transform: translateX(-50%); }
svg { inset: 0; width: 100%; height: 100%; overflow: visible; }
.guide { top: 0; height: 100%; border-left: 1px dashed #7dd3fc80; }
.dot { width: 8px; height: 8px; border-radius: 50%; background: #171f38; border: 2px solid #7dd3fc; transform: translate(-50%, -50%); }
.dense { width: 4px; height: 4px; }
.selected { width: 12px; height: 12px; background: white; border-color: #38bdf8; box-shadow: 0 0 0 5px #38bdf836; z-index: 1; }
@media (max-width: 560px) {
  .trend { padding: 12px; }
  .plot { height: 155px; margin-left: 46px; margin-right: 15px; }
  .date:not(:first-of-type):not(:last-of-type) { display: none; }
}
</style>
