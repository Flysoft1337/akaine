<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { requestJson } from '../api'

type Chart = { id:string; title:string; diff:number; cc:number; high:number|null; ct:number|null; predicted:number; after:number }
type Play = [string,number,number,number]
type Studio = {
  current:number; charts:Chart[]
  friends:{name:string;user_code:string;ptt:number|null;recent:number|null}[]
  profile:{bio?:string;palette?:string;badge?:string}
}
const tabs = ['推分模拟','成绩统计','游玩报告','好友','主页装扮']
const diffs = ['PST','PRS','FTR','BYD','ETR']
const tab = ref(0), data = ref<Studio>(), error = ref(''), busy = ref(false)
const query = ref(''), selected = ref(''), score = ref(9800000), clear = ref(true)
const caption = ref('9,800,000 · 通关')
const profile = ref({bio:'',palette:'default',badge:''}), saved = ref('')
const key = (c:Chart) => c.id+':'+c.diff
const label = (c:Chart) => c.title+' · '+diffs[c.diff]+' '+c.cc.toFixed(1)
const charts = computed(()=>data.value?.charts || [])
const matches = computed(()=>charts.value.filter(c=>(label(c)+' '+c.id).toLowerCase().includes(query.value.toLowerCase())))
const chosen = computed(()=>charts.value.find(c=>key(c)===selected.value))
const picks = computed(()=>matches.value.filter(c=>c.after>data.value!.current && c.high!=null)
  .sort((a,b)=>(b.high!-a.high!) || b.after-a.after).slice(0,6))
type EventRow = {name:string; song:string; diff:number; time:number; score:number; record:boolean}
type Report = {days:Record<string,number>;top:{k:string;gain:number}[];change:number|null}
const feed=ref<EventRow[]>([]), trend=ref<Play[]>([]), total=ref(0)
const summary=ref<Report>(), loading=ref(false)
const logUrl='/portal/api/studio/log?mode='
const low = computed(()=>Math.min(...trend.value.slice(-60).map(p=>p[3])))
const high = computed(()=>Math.max(...trend.value.slice(-60).map(p=>p[3])))
const points = computed(()=>trend.value.slice(-60).map((p,i,list)=>({
  x:10+580*i/Math.max(1,list.length-1),y:125-110*(p[3]-low.value)/Math.max(1,high.value-low.value),p
})))
function date(t:number){return new Date((t>1e11?t:t*1000)+28800000).toISOString().slice(0,10)}
const month = ref(date(Date.now()).slice(0,7)), annual = ref(false)
const period = computed(()=>month.value.slice(0,annual.value?4:7))
watch([tab,selected,period],async (_,__,cleanup)=>{
  if (!data.value) return
  const ctrl=new AbortController()
  cleanup(()=>ctrl.abort())
  const init={signal:ctrl.signal}
  error.value=''
  loading.value=true
  try{
    if(tab.value===0){
      trend.value=[]
      const c=chosen.value
      if(c)trend.value=(await requestJson<{plays:Play[]}>(logUrl+'chart&song='+encodeURIComponent(c.id)+'&diff='+c.diff,init)).plays
    }else if(tab.value===1){
      total.value=(await requestJson<{count:number}>(logUrl+'count',init)).count
    }else if(tab.value===2){
      summary.value=undefined
      if(period.value)summary.value=await requestJson<Report>(logUrl+'report&period='+period.value,init)
    }else if(tab.value===3){
      feed.value=[]
      feed.value=(await requestJson<{feed:EventRow[]}>(logUrl+'friends',init)).feed
    }
  }catch(e){if(!ctrl.signal.aborted)error.value=(e as Error).message}
  finally{if(!ctrl.signal.aborted)loading.value=false}
})
const report = computed(()=>{
  const days=new Map(Object.entries(summary.value?.days||{}))
  const count=[...days.values()].reduce((a,b)=>a+b,0)
  const change=summary.value?.change?.toFixed(3) ?? '—'
  const start = Date.parse(period.value+(annual.value?'-01-01':'-01')+'T00:00:00Z')
  const cells:string[]=[]
  for(let t=start;Number.isFinite(t) && date(t).startsWith(period.value);t+=86400000) cells.push(date(t))
  return {days,count,change,cells,top:summary.value?.top||[]}
})
const stats = computed(()=>diffs.map((name,d)=>{
  const all=charts.value.filter(c=>c.diff===d), played=all.filter(c=>c.high!=null)
  return [name,played.length+'/'+all.length,all.length?(100*played.filter(c=>c.ct).length/all.length).toFixed(1)+'%':'—',
    played.filter(c=>c.ct===3).length,played.filter(c=>c.ct===2).length,played.filter(c=>c.high!>=9900000).length]
}))
async function simulate(){
  busy.value=true
  error.value=''
  try {
    const result=await requestJson<Pick<Studio,'current'|'charts'>>('/portal/api/studio?simulate=1&score='+score.value+'&clear='+Number(clear.value))
    Object.assign(data.value!,result)
    caption.value=score.value.toLocaleString()+(clear.value?' · 通关':' · Track Lost')
  } catch(e){error.value=(e as Error).message}
  finally{busy.value=false}
}
async function save(){
  saved.value=''
  try {
    await requestJson('/portal/api/studio/profile',{method:'POST',body:JSON.stringify(profile.value)})
    saved.value='已保存，访问我的主页可查看'
  } catch(e){saved.value=(e as Error).message}
}
async function download(csv:boolean){
  let plays:Play[]
  try{plays=(await requestJson<{plays:Play[]}>(logUrl+'export')).plays}
  catch(e){error.value=(e as Error).message;return}
  const body=csv?['song_id,difficulty,time_played,score',...plays.map(([id,d,t,s])=>[id.replace(/[^a-zA-Z0-9_]/g,''),diffs[d],t,s].join(','))].join('\r\n'):JSON.stringify(plays.map(([song_id,difficulty,time_played,score])=>({song_id,difficulty,time_played,score})))
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([body],{type:csv?'text/csv':'application/json'}))
  a.download='Arclight.'+(csv?'csv':'json')
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}
onMounted(async()=>{
  try {
    data.value=await requestJson<Studio>('/portal/api/studio')
    Object.assign(profile.value,data.value.profile)
    const first=picks.value[0]||charts.value.find(c=>c.high!=null)||charts.value[0]
    if(first) selected.value=key(first)
  } catch(e){error.value=(e as Error).message}
})
</script>
<template>
  <article class="studio">
    <div class="row"><h2>我的成绩</h2><strong v-if="data">PTT {{ data.current.toFixed(3) }}</strong></div>
    <nav class="row"><button v-for="(t,i) in tabs" :key="t" class="btn" :class="{'btn-primary':tab===i}" @click="tab=i">{{ t }}</button></nav>
    <p v-if="error" class="alert alert-error">{{ error }}</p>
    <p v-else-if="!data">正在读取成绩…</p>
    <p v-if="loading" role="status">读取记录中…</p>
    <template v-if="data">
      <section v-if="tab===0" class="card">
        <form class="row" @submit.prevent="simulate">
          <label>目标分数 <input class="input" style="width:150px" type="number" v-model="score" min="0" max="10000000" required :disabled="busy"></label>
          <label><input type="checkbox" v-model="clear" :disabled="busy"> 通关</label>
          <button class="btn btn-primary" :disabled="busy">模拟 PTT</button>
        </form>
        <h3>推荐 · {{ caption }}</h3>
        <p>仅列能提升 PTT 的已玩谱面，优先显示最接近目标的成绩。模拟不会写入游戏。</p>
        <input class="input" v-model.trim="query" placeholder="搜索曲名、ID 或难度" @input="selected=''">
        <div class="tiles">
          <button v-for="c in picks" :key="key(c)" class="btn" :class="{'btn-primary':key(c)===selected}" @click="selected=key(c)">
            {{ label(c) }}<br>{{ c.high?.toLocaleString() }}　+{{ (c.after-data.current).toFixed(3) }}
          </button>
        </div>
        <p v-if="!picks.length">没有符合条件的推荐，可直接选择谱面模拟。</p>
        <select v-model="selected" class="input" aria-label="选择谱面">
          <option value="">选择谱面 · {{ matches.length }} 张</option>
          <option v-for="c in matches" :key="key(c)" :value="key(c)">{{ label(c) }}</option>
        </select>
        <template v-if="chosen">
          <h3>单曲 Potential {{ chosen.predicted.toFixed(3) }}　PTT {{ data.current.toFixed(3) }} → {{ chosen.after.toFixed(3) }}</h3>
          <p>个人最佳 {{ chosen.high?.toLocaleString() || '—' }} · 共 {{ trend.length }} 次记录</p>
          <figure v-if="points.length">
            <figcaption>最近 {{ points.length }} 次 · {{ low.toLocaleString() }} – {{ high.toLocaleString() }}</figcaption>
            <svg viewBox="0 0 600 140" width="100%" role="img" aria-label="单曲分数趋势">
              <polyline :points="points.map(v=>v.x+','+v.y).join(' ')" fill="none" stroke="var(--accent)" stroke-width="3"/>
              <circle v-for="v in points" :key="v.x" :cx="v.x" :cy="v.y" r="4" fill="var(--accent-2)"><title>{{ date(v.p[2]) }} · {{ v.p[3] }}</title></circle>
            </svg>
            <div class="row" style="justify-content:space-between">{{ date(points[0].p[2]) }}<span>{{ date(points[points.length-1].p[2]) }}</span></div>
          </figure>
          <details v-if="trend.length"><summary>全部游玩记录</summary><p v-for="p in trend.slice().reverse()" :key="p[2]">{{ date(p[2]) }}　{{ p[3].toLocaleString() }}</p></details>
        </template>
      </section>
      <section v-else-if="tab===1" class="card" style="overflow:auto">
        <h3>定数谱面完成情况</h3>
        <table><thead><tr><th v-for="h in ['难度','已玩 / 总数','通关率','PM','FR','EX+ 以上']" :key="h">{{ h }}</th></tr></thead>
        <tbody><tr v-for="r in stats" :key="r[0]"><td v-for="(v,i) in r" :key="i">{{ v }}</td></tr></tbody></table>
        <p>通关率按已通关谱面占全部谱面的比例计算，PM 与 FR 分开统计。导出包含全部 {{ total }} 条游玩日志。</p>
        <div class="row"><button class="btn" @click="download(true)">导出 CSV</button><button class="btn" @click="download(false)">导出 JSON</button></div>
      </section>
      <section v-else-if="tab===2" class="card">
        <div class="row"><input class="input" style="width:auto" type="month" v-model="month" aria-label="报告月份"><label><input type="checkbox" v-model="annual"> 全年</label></div>
        <h3>{{ period }} · 游玩 {{ report.count }} 次 · 活跃 {{ report.days.size }} 天</h3>
        <p>期内首末 PTT 记录变化 {{ report.change }} · 北京时间</p>
        <div class="heat"><span v-for="day in report.cells" :key="day" :title="day+' · '+(report.days.get(day)||0)+' 次'" :style="{background:report.days.has(day)?'var(--accent)':'var(--border)',opacity:Math.min(1,.4+(report.days.get(day)||0)/10)}"></span></div>
        <p>每格一天，颜色越深游玩越多。</p>
        <h3>期内首次到最佳 · 进步最多</h3>
        <p v-for="g in report.top" :key="g.k">{{ g.k }}　+{{ g.gain.toLocaleString() }}</p><p v-if="!report.top.length">暂无重复游玩的提分记录</p>
      </section>
      <section v-else-if="tab===3" class="card">
        <h3>好友动态 · 最近 30 次</h3>
        <p v-if="!loading && !feed.length">暂无公开好友的游玩记录。</p>
        <div v-for="(event,i) in feed" :key="i" class="activity">
          <div><strong>{{ event.name }}</strong> · {{ charts.find(c=>c.id===event.song && c.diff===event.diff)?.title || event.song }} {{ diffs[event.diff] }}
          <br><small>{{ new Date(event.time>1e11?event.time:event.time*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}) }} 北京时间</small></div>
          <strong><span v-if="event.record">新纪录 · </span>{{ event.score.toLocaleString() }}</strong>
        </div>
        <h3>好友榜 · 仅公开主页</h3>
        <p v-if="!data.friends.length">暂无可展示的好友。</p>
        <p v-for="(f,i) in data.friends" :key="f.user_code"><router-link :to="'/u/'+f.user_code">{{ f.ptt==null?'—':i+1 }}　{{ f.name }}</router-link>　PTT {{ f.ptt==null?'—':(f.ptt/100).toFixed(3) }}　最近刷新最佳 {{ f.recent?date(f.recent):'—' }}</p>
      </section>
      <form v-else class="card" @submit.prevent="save">
        <h3>个人签名</h3><input v-model.trim="profile.bio" maxlength="80" class="input" placeholder="最多 80 字">
        <h3>主页背景</h3><select v-model="profile.palette" class="input"><option value="default">默认</option><option value="sky">晴空</option><option value="rose">晚霞</option></select>
        <h3>展示达成数</h3><select v-model="profile.badge" class="input"><option value="">不展示</option><option>PM</option><option>FR</option><option>EX+</option></select>
        <p><button class="btn btn-primary">保存主页</button> {{ saved }}</p>
      </form>
    </template>
  </article>
</template>
<style scoped>
.activity{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:14px 0;border-bottom:1px solid var(--border);overflow-wrap:anywhere}
.activity span{color:var(--success)}
.activity small{color:var(--text-dim)}
.studio{display:grid;gap:18px;grid-template-columns:minmax(0,1fr)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,235px),1fr));gap:10px;margin:16px 0}
.tiles button{white-space:normal;display:block;text-align:left;line-height:1.8;overflow-wrap:anywhere}
p,figcaption{color:var(--text-dim)}
figure{margin:18px 0}
.heat{display:grid;grid-template-rows:repeat(7,1fr);grid-auto-flow:column;grid-auto-columns:15px;gap:4px;overflow:auto}
.heat span{height:15px;border-radius:4px}
th,td{text-align:left;white-space:nowrap;padding:12px}
table{width:100%;font-variant-numeric:tabular-nums}
</style>
