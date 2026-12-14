<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { portalApi, setCsrfToken } from '../api'
import { authState, fetchMe } from '../store/auth'

onMounted(() => {
  fetchMe()
})

const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const pwSubmitting = ref(false)
const pwError = ref('')
const pwSuccess = ref('')

const revokeSubmitting = ref(false)
const revokeMsg = ref('')
const revokeErr = ref('')

async function onChangePassword() {
  pwError.value = ''
  pwSuccess.value = ''
  if (!currentPassword.value || !newPassword.value) {
    pwError.value = '请完整填写当前密码与新密码'
    return
  }
  if (newPassword.value !== confirmPassword.value) {
    pwError.value = '两次输入的新密码不一致'
    return
  }
  if (newPassword.value.length < 8 || newPassword.value.length > 32) {
    pwError.value = '新密码长度需为 8 至 32 位'
    return
  }
  pwSubmitting.value = true
  try {
    const res = await portalApi.changePassword(currentPassword.value, newPassword.value)
    setCsrfToken(res.csrf)
    currentPassword.value = ''
    newPassword.value = ''
    confirmPassword.value = ''
    pwSuccess.value = res.message
    await fetchMe()
  } catch (err: any) {
    pwError.value = err?.message || '修改密码失败'
  } finally {
    pwSubmitting.value = false
  }
}

async function onRevokeSessions() {
  revokeMsg.value = ''
  revokeErr.value = ''
  revokeSubmitting.value = true
  try {
    const res = await portalApi.revokeSessions()
    revokeMsg.value = res.message
    await fetchMe()
  } catch (err: any) {
    revokeErr.value = err?.message || '操作失败'
  } finally {
    revokeSubmitting.value = false
  }
}
</script>

<template>
  <div style="max-width: 580px; margin: 12px auto; display: grid; gap: 18px">
    <section class="card">
      <h2 style="margin: 0 0 6px">修改游戏账号密码</h2>
      <p style="margin: 0 0 16px; color: var(--text-dim); font-size: 0.9rem">
        修改成功后，所有游戏客户端的登录状态以及其他网页会话都会立即下线，需要在客户端重新登录。
      </p>
      <div v-if="pwError" class="alert alert-error">{{ pwError }}</div>
      <div v-if="pwSuccess" class="alert alert-success">{{ pwSuccess }}</div>

      <form @submit.prevent="onChangePassword">
        <div class="form-group">
          <label for="cur-pw">当前密码</label>
          <input id="cur-pw" v-model="currentPassword" class="input" type="password" autocomplete="current-password" />
        </div>
        <div class="form-group">
          <label for="new-pw">新密码（8~32 位，首尾不能有空格）</label>
          <input id="new-pw" v-model="newPassword" class="input" type="password" autocomplete="new-password" />
        </div>
        <div class="form-group">
          <label for="confirm-pw">确认新密码</label>
          <input id="confirm-pw" v-model="confirmPassword" class="input" type="password" autocomplete="new-password" />
        </div>
        <button class="btn btn-primary" type="submit" :disabled="pwSubmitting">
          {{ pwSubmitting ? '正在保存...' : '确认修改密码' }}
        </button>
      </form>
    </section>

    <section class="card">
      <h3 style="margin: 0 0 6px">游戏设备登录会话</h3>
      <p style="margin: 0 0 14px; color: var(--text-dim); font-size: 0.9rem">
        当前活跃游戏客户端会话数：
        <strong class="num" style="color: var(--text)">{{ authState.user?.active_game_sessions ?? 0 }}</strong>
      </p>
      <div v-if="revokeErr" class="alert alert-error">{{ revokeErr }}</div>
      <div v-if="revokeMsg" class="alert alert-success">{{ revokeMsg }}</div>
      <button class="btn btn-danger" type="button" :disabled="revokeSubmitting" @click="onRevokeSessions">
        {{ revokeSubmitting ? '正在处理...' : '踢出所有游戏设备登录' }}
      </button>
    </section>
  </div>
</template>
