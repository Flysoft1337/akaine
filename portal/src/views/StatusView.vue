<script setup lang="ts">
import { onMounted,onUnmounted,ref } from 'vue'
import { requestJson } from '../api'
const busy=ref(false),stamp=ref('')
const status=ref<Record<string,string>>({})
const days=ref<[string,number,number,number,number,number,number][]>([])
let timer:number
async function refresh(){
  if(busy.value||document.hidden)return
  busy.value=true
  const ctrl=new AbortController()
  const timeout=setTimeout(()=>ctrl.abort(),8000)
  const init={signal:ctrl.signal,cache:'no-store' as const}
  const [api,link,history]=await Promise.allSettled([
    requestJson<{maintenance:boolean;database:boolean}>('/portal/api/health',init),
    requestJson<{status:string}>('/portal/api/linkplay/rooms',init),
    requestJson<{days:typeof days.value}>('/portal/api/history',init)
  ])
  clearTimeout(timeout)
  if(history.status==='fulfilled') days.value=history.value.days
  const info=api.status==='fulfilled'?api.value:null
  status.value={
    '门户 API':info?.database!=null?'正常':'无法连接',
    '游戏服务':info?.maintenance==null?'未知':info.maintenance?'维护中':'未开启维护',
    '曲库数据库':info?.database==null?'未知':info.database?'正常':'读取异常',
    'Link Play':link.status==='fulfilled'?link.value.status==='online'?'正常':link.value.status==='disabled'?'未启用':'离线':'无法连接'
  }
  stamp.value=new Date().toLocaleTimeString()
  busy.value=false
}
onMounted(()=>{refresh();timer=window.setInterval(refresh,60000);document.addEventListener('visibilitychange',refresh)})
onUnmounted(()=>{clearInterval(timer);document.removeEventListener('visibilitychange',refresh)})
</script>
<template>
  <section class="card status">
    <header><h2>服务状态</h2><button class="btn btn-sm" :disabled="busy" @click="refresh">{{ busy?'检查中…':'立即刷新' }}</button></header>
    <p>前台每分钟检查一次 <span v-if="stamp">· 上次检查 {{ stamp }}</span></p>
    <LoadingRows v-if="!stamp" />
    <div v-for="(value,name) in status" :key="name">{{ name }}<strong :class="{ok:['正常','未开启维护'].includes(value)}">{{ value }}</strong></div>
    <p>游戏服务显示维护开关。手机到游戏服务器的直连线路、实际登录和下载速度需在客户端确认。</p>
    <h3>近 7 天 · 源站健康度</h3>
    <p>北京时间，每分钟采样。百分比仅按实际采样计算，维护单独计数。</p>
    <p v-if="!days.length">暂无采样</p>
    <article v-for="[day,n,api,db,link,maintenance,last] in days" :key="day">
      <b>{{ day }}</b> · {{ n }} 次 · 维护 {{ maintenance }} 次 · 最后 {{ new Date(last*1000).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'}) }}
      <p>API {{ (api*100/n).toFixed(2) }}%　数据库 {{ (db*100/n).toFixed(2) }}%　Link Play {{ (link*100/n).toFixed(2) }}%</p>
    </article>
    <router-link to="/download">客户端下载</router-link>
  </section>
</template>
<style scoped>
.status{max-width:720px;margin:auto}
header,div{display:flex;align-items:center;justify-content:space-between;gap:10px}
div{padding:20px 0;border-top:1px solid var(--border)}
p{color:var(--text-dim);line-height:1.7}
strong{color:var(--warning)}.ok{color:var(--success)}
</style>
