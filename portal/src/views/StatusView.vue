<script setup lang="ts">
import { onMounted,onUnmounted,ref } from 'vue'
import { requestJson } from '../api'
const busy=ref(false),stamp=ref('')
const status=ref<Record<string,string>>({})
let timer:number
async function refresh(){
  if(busy.value||document.hidden)return
  busy.value=true
  const ctrl=new AbortController()
  const timeout=setTimeout(()=>ctrl.abort(),8000)
  const init={signal:ctrl.signal,cache:'no-store' as const}
  const [api,link]=await Promise.allSettled([
    requestJson<{maintenance:boolean;database:boolean}>('/portal/api/health',init),
    requestJson<{status:string}>('/portal/api/linkplay/rooms',init)
  ])
  clearTimeout(timeout)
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
