<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { loginUser } from '../store/auth'

const route = useRoute()
const router = useRouter()

const username = ref('')
const password = ref('')
const submitting = ref(false)
const error = ref('')

async function onSubmit() {
  error.value = ''
  const u = username.value.trim()
  if (!u || !password.value) {
    error.value = '请输入用户名（或好友码）和密码'
    return
  }
  submitting.value = true
  try {
    await loginUser(u, password.value)
    const raw = route.query.redirect
    const safeRedirect =
      typeof raw === 'string' &&
      raw.startsWith('/') &&
      !raw.startsWith('//') &&
      !raw.startsWith('/\\') &&
      !raw.startsWith('/login')
        ? raw
        : '/me'
    router.replace(safeRedirect)
  } catch (err: any) {
    error.value = err?.message || '登录失败'
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="card form-box">
    <h2 style="margin: 0 0 6px">玩家登录</h2>
    <p style="margin: 0 0 18px; color: var(--text-dim); font-size: 0.9rem">
      使用游戏账号用户名（或 9 位好友码）与游戏密码登录。
    </p>
    <div v-if="error" class="alert alert-error">{{ error }}</div>
    <form @submit.prevent="onSubmit">
      <div class="form-group">
        <label for="login-username">用户名 / 好友码</label>
        <input
          id="login-username"
          v-model="username"
          class="input"
          type="text"
          autocomplete="username"
          placeholder="请输入用户名或 9 位好友码"
        />
      </div>
      <div class="form-group">
        <label for="login-password">密码</label>
        <input
          id="login-password"
          v-model="password"
          class="input"
          type="password"
          autocomplete="current-password"
          placeholder="请输入游戏账号密码"
        />
      </div>
      <button class="btn btn-primary" style="width: 100%" type="submit" :disabled="submitting">
        {{ submitting ? '正在登录...' : '登录' }}
      </button>
    </form>
    <p><router-link to="/join">使用邀请码注册</router-link></p>
  </div>
</template>
