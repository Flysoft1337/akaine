<script setup lang="ts">
import { onMounted, ref } from 'vue'
import {
  formatTime,
  portalApi,
  setCsrfToken,
  type GameSessionItem,
  type OwnedCharacterItem,
  type PresentInboxItem,
} from '../api'
import { authState, fetchMe } from '../store/auth'

const isPublic = ref(true)
const isHideRating = ref(false)
const favoriteChar = ref(-1)
const characters = ref<OwnedCharacterItem[]>([])
const profileSaving = ref(false)
const profileMsg = ref('')
const profileErr = ref('')

const redeemCode = ref('')
const redeemSubmitting = ref(false)
const redeemMsg = ref('')
const redeemErr = ref('')

const presents = ref<PresentInboxItem[]>([])
const presentsLoading = ref(false)

const sessions = ref<GameSessionItem[]>([])
const sessionsLoading = ref(false)
const sessionErr = ref('')

const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const pwSubmitting = ref(false)
const pwError = ref('')
const pwSuccess = ref('')

const revokeSubmitting = ref(false)
const revokeMsg = ref('')
const revokeErr = ref('')

async function loadSelfServiceData() {
  await fetchMe()
  if (authState.user) {
    isPublic.value = authState.user.is_profile_public
    isHideRating.value = authState.user.is_hide_rating
  }
  presentsLoading.value = true
  sessionsLoading.value = true
  try {
    const [charsRes, presRes, sessRes] = await Promise.all([
      portalApi.getMyCharacters(),
      portalApi.getMyPresents(),
      portalApi.getMySessions(),
    ])
    characters.value = charsRes.items
    favoriteChar.value = charsRes.favorite_character
    presents.value = presRes.items
    sessions.value = sessRes.items
  } catch {
    // partial load tolerated
  } finally {
    presentsLoading.value = false
    sessionsLoading.value = false
  }
}

onMounted(loadSelfServiceData)

async function onSaveProfile() {
  profileMsg.value = ''
  profileErr.value = ''
  profileSaving.value = true
  try {
    await portalApi.updateMyProfile({
      is_profile_public: isPublic.value,
      is_hide_rating: isHideRating.value,
      favorite_character: favoriteChar.value,
    })
    profileMsg.value = '展示与隐私设置已保存'
    await fetchMe()
  } catch (err: any) {
    profileErr.value = err?.message || '保存失败'
  } finally {
    profileSaving.value = false
  }
}

async function onRedeem() {
  redeemMsg.value = ''
  redeemErr.value = ''
  const code = redeemCode.value.trim()
  if (!code) {
    redeemErr.value = '请输入兑换码'
    return
  }
  redeemSubmitting.value = true
  try {
    const res = await portalApi.redeemCode(code)
    redeemCode.value = ''
    const summary = res.items.map((i) => `${i.item_id} x${i.amount}`).join('、')
    redeemMsg.value = `兑换成功！获得：${summary || '奖励已发放'}${res.mailbox_fragments > 0 ? `（其中 ${res.mailbox_fragments} 残片已发往游戏内邮箱）` : ''}`
    const presRes = await portalApi.getMyPresents()
    presents.value = presRes.items
  } catch (err: any) {
    redeemErr.value = err?.message || '兑换失败'
  } finally {
    redeemSubmitting.value = false
  }
}

async function onRevokeOne(tokenId: string) {
  sessionErr.value = ''
  try {
    await portalApi.revokeGameSession(tokenId)
    sessions.value = sessions.value.filter((s) => s.token_id !== tokenId)
    await fetchMe()
  } catch (err: any) {
    sessionErr.value = err?.message || '踢出设备失败'
  }
}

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
    await loadSelfServiceData()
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
    sessions.value = []
    await fetchMe()
  } catch (err: any) {
    revokeErr.value = err?.message || '操作失败'
  } finally {
    revokeSubmitting.value = false
  }
}
</script>

<template>
  <div style="max-width: 720px; margin: 12px auto; display: grid; gap: 18px">
    <section class="card">
      <h2 style="margin: 0 0 6px">主页展示与隐私设置</h2>
      <p style="margin: 0 0 14px; color: var(--text-dim); font-size: 0.9rem">
        控制他人能否查看你的门户主页、Potential 数值，以及对外展示的搭档头像。
      </p>
      <div v-if="profileErr" class="alert alert-error">{{ profileErr }}</div>
      <div v-if="profileMsg" class="alert alert-success">{{ profileMsg }}</div>

      <form style="display: grid; gap: 12px" @submit.prevent="onSaveProfile">
        <label style="display: flex; align-items: center; gap: 10px; cursor: pointer">
          <input v-model="isPublic" type="checkbox" />
          <span>允许公开访问我的门户主页与全服榜单</span>
        </label>
        <label style="display: flex; align-items: center; gap: 10px; cursor: pointer">
          <input v-model="isHideRating" type="checkbox" />
          <span>对外隐藏 Potential（仅自己登录可见）</span>
        </label>
        <div class="form-group" style="margin-bottom: 0">
          <label for="fav-char">对外展示搭档（Favorite Character）</label>
          <select id="fav-char" v-model.number="favoriteChar" class="input">
            <option :value="-1">跟随游戏当前选中搭档</option>
            <option v-for="ch in characters" :key="ch.character_id" :value="ch.character_id">
              #{{ ch.character_id }} {{ ch.name }} (Lv.{{ ch.level }})
            </option>
          </select>
        </div>
        <div>
          <button class="btn btn-primary" type="submit" :disabled="profileSaving">
            {{ profileSaving ? '保存中...' : '保存设置' }}
          </button>
        </div>
      </form>
    </section>

    <section class="card">
      <h2 style="margin: 0 0 6px">兑换码核销</h2>
      <p style="margin: 0 0 14px; color: var(--text-dim); font-size: 0.9rem">
        在此直接核销兑换码；奖励中的残片会同步发送至你的游戏内邮箱。
      </p>
      <div v-if="redeemErr" class="alert alert-error">{{ redeemErr }}</div>
      <div v-if="redeemMsg" class="alert alert-success">{{ redeemMsg }}</div>
      <form style="display: flex; gap: 10px; flex-wrap: wrap" @submit.prevent="onRedeem">
        <input v-model="redeemCode" class="input" style="max-width: 280px" placeholder="输入兑换码" />
        <button class="btn btn-primary" type="submit" :disabled="redeemSubmitting">
          {{ redeemSubmitting ? '核销中...' : '立即兑换' }}
        </button>
      </form>
    </section>

    <section class="card">
      <h3 style="margin: 0 0 8px">未领取的游戏邮箱礼物 ({{ presents.length }})</h3>
      <div v-if="presentsLoading" style="color: var(--text-dim)">加载中...</div>
      <div v-else-if="!presents.length" style="color: var(--text-dim); font-size: 0.9rem">
        当前没有待领取的游戏邮箱礼物。
      </div>
      <div v-else style="display: grid; gap: 10px">
        <div
          v-for="p in presents"
          :key="p.present_id"
          style="padding: 10px 12px; border-radius: 10px; background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)"
        >
          <div style="font-weight: 700">{{ p.description }}</div>
          <div style="font-size: 0.85rem; color: var(--text-dim); margin-top: 4px">
            内容：{{ p.items.map((i) => `${i.item_id} x${i.amount}`).join('、') || '—' }} ·
            有效期至 {{ formatTime(p.expire_ts) }}
          </div>
        </div>
      </div>
    </section>

    <section class="card">
      <h3 style="margin: 0 0 6px">活跃游戏设备会话 ({{ sessions.length }})</h3>
      <p style="margin: 0 0 12px; color: var(--text-dim); font-size: 0.9rem">
        可单独踢出某个设备，或一键踢出所有在线客户端。
      </p>
      <div v-if="sessionErr" class="alert alert-error">{{ sessionErr }}</div>
      <div v-if="revokeErr" class="alert alert-error">{{ revokeErr }}</div>
      <div v-if="revokeMsg" class="alert alert-success">{{ revokeMsg }}</div>

      <div v-if="sessionsLoading" style="color: var(--text-dim)">加载中...</div>
      <div v-else-if="sessions.length" style="display: grid; gap: 8px; margin-bottom: 14px">
        <div
          v-for="s in sessions"
          :key="s.token_id"
          style="display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 8px 12px; border-radius: 8px; background: rgba(255,255,255,0.04)"
        >
          <div style="font-size: 0.86rem">
            <code>{{ s.device }}</code> · <code>{{ s.ip }}</code> · {{ formatTime(s.login_time) }}
          </div>
          <button class="btn btn-sm" type="button" @click="onRevokeOne(s.token_id)">踢出</button>
        </div>
      </div>

      <button class="btn btn-danger" type="button" :disabled="revokeSubmitting" @click="onRevokeSessions">
        {{ revokeSubmitting ? '处理中...' : '踢出全部游戏登录设备' }}
      </button>
    </section>

    <section class="card">
      <h2 style="margin: 0 0 6px">修改游戏账号密码</h2>
      <p style="margin: 0 0 14px; color: var(--text-dim); font-size: 0.9rem">
        修改成功后，所有游戏客户端的登录状态以及其他网页会话都会立即下线。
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
  </div>
</template>
