<script setup lang="ts">
import { ref,onMounted } from 'vue'
import { requestJson } from '../api'
type Inbox = { news:string;friends:[number,string][];notices:[number,string,number][];invites:[string,number][];gifts:number }
const data=ref<Inbox>(),busy=ref(false),error=ref('')
async function refresh(id?:number){
  if(busy.value)return
  busy.value=true
  error.value=''
  try{
    if(id)await requestJson('/portal/api/messages/follow/'+id,{method:'POST',body:'{}'})
    data.value=await requestJson<Inbox>('/portal/api/messages',{cache:'no-store'})
  }catch(e){ error.value=(e as Error).message }
  finally{busy.value=false}
}
onMounted(()=>refresh())
</script>
<template>
<section class="card inbox">
  <header><h2>消息中心</h2><button class="btn btn-sm" :disabled="busy" @click="refresh()">刷新</button></header>
  <p v-if="error" role="alert">{{ error }}</p>
  <LoadingRows v-if="!data && busy"/>
  <template v-if="data">
    <h3>门户公告</h3><p>{{ data.news || '暂无公告' }}</p>
    <h3>好友 · {{ data.friends.length }} 人可回加</h3>
    <div v-for="[id,name] in data.friends" :key="id"><span>{{ name }} 已添加你</span><button class="btn btn-sm" :disabled="busy" @click="refresh(id)">回加</button></div>
    <h3>Link Play 邀请</h3>
    <p v-if="!data.invites.length">暂无有效邀请</p>
    <p v-for="([name,time],i) in data.invites" :key="i">{{ name }} · {{ new Date(time).toLocaleTimeString() }} · 请在游戏内处理</p>
    <h3>系统通知</h3>
    <router-link v-if="data.gifts" to="/settings">{{ data.gifts }} 份待领取礼物 →</router-link>
    <p v-else-if="!data.notices.length">暂无通知</p>
    <article v-for="[id,body,time] in data.notices" :key="id"><small>{{ new Date(time*1000).toLocaleString() }}</small><p>{{ body }}</p></article>
  </template>
</section>
</template>
<style scoped>
.inbox{max-width:780px;margin:auto;overflow-wrap:anywhere}
header,div{display:flex;align-items:center;justify-content:space-between;gap:12px}
h3{padding-top:22px;border-top:1px solid var(--border);margin-top:24px}
p{white-space:pre-wrap;line-height:1.7}small{color:var(--text-dim)}
</style>
