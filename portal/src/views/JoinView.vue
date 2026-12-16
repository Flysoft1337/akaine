<script setup lang="ts">
import { ref } from 'vue'
import { requestJson } from '../api'
const name = ref(''), password = ref(''), code = ref(''), error = ref('')
const busy = ref(false), done = ref(false)
const fragment = location.hash.slice(1)
if (/^invite=[a-f0-9]{32}$/.test(fragment)) {
  code.value = fragment.slice(7)
  history.replaceState(history.state, '', location.pathname)
}
async function join(){
  busy.value = true
  try {
    await requestJson('/portal/api/join', {method:'POST',body:JSON.stringify({name:name.value,password:password.value,code:code.value})})
    password.value = code.value = ''
    error.value = ''
    done.value = true
  } catch(e){error.value = (e as Error).message}
  finally {busy.value=false}
}
</script>
<template>
  <section class="card form-box">
    <h2>邀请注册</h2>
    <p v-if="done">账号已创建。<router-link to="/login">去登录</router-link></p>
    <form v-else @submit.prevent="join">
      <p v-if="!code">在指定 QQ 群发送 <code>/申请邀请码</code>，打开机器人私聊的链接即可自动填写。</p>
      <label>邀请码<input class="input" type="password" required v-model.trim="code" autocomplete="off"></label>
      <label>用户名 · 3–16 位字母或数字<input class="input" required pattern="[a-zA-Z0-9]{3,16}" v-model="name" autocomplete="username"></label>
      <label>密码 · 8–32 位<input class="input" required type="password" minlength="8" maxlength="32" v-model="password" autocomplete="new-password"></label>
      <p role="alert">{{ error }}</p><button class="btn btn-primary" :disabled="busy">创建账号</button>
    </form>
  </section>
</template>
<style scoped>label{display:grid;gap:8px;margin:18px 0}</style>
