<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  charIconUrl,
  formatTime,
  portalApi,
  setCsrfToken,
  type FriendItem,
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

const friends = ref<FriendItem[]>([])
const friendsLoading = ref(false)
const friendErr = ref('')
const friendMsg = ref('')
const maxFriend = ref(0)
const newFriendCode = ref('')
const friendBusy = ref(false)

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

const ready = ref(false)
const picker = ref<HTMLDialogElement>()
const draft = ref(-1)
const query = ref('')
const selected = computed(() => characters.value.find(ch =>
  favoriteChar.value === -1 ? ch.is_selected : ch.character_id === favoriteChar.value))
const matches = computed(() => characters.value.filter(ch =>
  ch.name.toLowerCase().includes(query.value.trim().toLowerCase())))

function openPicker() {
  draft.value = favoriteChar.value
  query.value = ''
  picker.value?.showModal()
}

watch([favoriteChar, isPublic, isHideRating], () => { profileMsg.value = '' })

const presentErr = ref('')
async function loadFriends() {
  friendsLoading.value = true
  friendErr.value = ''
  try {
    const res = await portalApi.getMyFriends()
    friends.value = res.items
    maxFriend.value = res.max_friend
  } catch {
    friendErr.value = '好友列表加载失败'
  } finally {
    friendsLoading.value = false
  }
}

async function loadSelfServiceData() {
  presentsLoading.value = sessionsLoading.value = true
  presentErr.value = sessionErr.value = ''
  friendsLoading.value = true
  profileErr.value = friendErr.value = ''
  const owner = authState.user
  try {
    const data = await portalApi.getSettings()
    if (owner !== authState.user || owner?.user_id !== data.user.user_id) return
    authState.user = data.user
    authState.refreshedAt = Date.now()
    isPublic.value = data.user.is_profile_public
    isHideRating.value = data.user.is_hide_rating
    characters.value = data.characters.items
    favoriteChar.value = data.characters.favorite_character
    friends.value = data.friends.items
    maxFriend.value = data.friends.max_friend
    sessions.value = data.sessions.items
    presents.value = data.presents.items
    ready.value = true
  } catch {
    profileErr.value = friendErr.value = presentErr.value = sessionErr.value = '设置加载失败，请重试'
    ready.value = false
  } finally {
    friendsLoading.value = presentsLoading.value = sessionsLoading.value = false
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

async function onAddFriend() {
  friendMsg.value = ''
  friendErr.value = ''
  const code = newFriendCode.value.trim()
  if (!/^[0-9]{9}$/.test(code)) {
    friendErr.value = '请输入 9 位数字好友码'
    return
  }
  friendBusy.value = true
  try {
    const res = await portalApi.addFriend(code)
    newFriendCode.value = ''
    friendMsg.value = `已添加好友：${res.friend.name}`
    await loadFriends()
  } catch (err: any) {
    friendErr.value = err?.message || '添加失败'
  } finally {
    friendBusy.value = false
  }
}

async function onRemoveFriend(f: FriendItem) {
  friendMsg.value = ''
  friendErr.value = ''
  friendBusy.value = true
  try {
    await portalApi.removeFriend(f.user_id)
    friendMsg.value = `已删除好友：${f.name}`
    friends.value = friends.value.filter(x => x.user_id !== f.user_id)
  } catch (err: any) {
    friendErr.value = err?.message || '删除失败'
  } finally {
    friendBusy.value = false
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
  <div class="settings-page">
    <section class="card">
      <h2>主页与隐私</h2>
      <div v-if="profileErr" class="alert alert-error">{{ profileErr }}
        <button v-if="!ready" class="btn btn-sm" @click="loadSelfServiceData">重试</button>
      </div>
      <div v-if="profileMsg" role="status" class="alert alert-success">{{ profileMsg }}</div>
      <form v-if="ready" class="profile-layout" @submit.prevent="onSaveProfile">
        <fieldset :disabled="profileSaving">
          <label class="setting-row">
            <span>公开个人主页<small>允许其他玩家查看主页及全服排名</small></span>
            <input v-model="isPublic" type="checkbox" role="switch" />
          </label>
          <label class="setting-row">
            <span>隐藏 Potential<small>开启后仅自己可见</small></span>
            <input v-model="isHideRating" type="checkbox" role="switch" />
          </label>
          <div class="setting-row">
            <img v-if="selected" :src="charIconUrl(selected.character_id, selected.is_uncapped)" alt="" />
            <span>{{ selected?.name || '展示搭档' }}
              <small>{{ favoriteChar === -1 ? '跟随游戏' : '固定展示' }}<template v-if="selected"> · Lv.{{ selected.level }}</template></small>
            </span>
            <button class="btn" type="button" @click="openPicker">更换搭档</button>
          </div>
        </fieldset>
        <aside class="visitor" aria-live="polite">
          <small>访客视角</small>
          <template v-if="isPublic">
            <img v-if="selected" :src="charIconUrl(selected.character_id, selected.is_uncapped)" alt="" />
            <strong>{{ authState.user?.name }}</strong>
            <span>Potential · {{ isHideRating ? '已隐藏' : authState.user?.ptt_display }}</span>
          </template>
          <strong v-else>主页未公开</strong>
        </aside>
        <button class="btn btn-primary save" :disabled="profileSaving">{{ profileSaving ? '保存中…' : '保存设置' }}</button>
      </form>
      <small v-else-if="!profileErr">正在加载展示设置…</small>
      <dialog ref="picker" aria-labelledby="picker-title">
        <form method="dialog" class="picker" @submit.prevent="favoriteChar = draft; picker?.close()">
          <header><h3 id="picker-title">选择展示搭档</h3>
            <button class="btn" type="button" aria-label="关闭" @click="picker?.close()">×</button>
          </header>
          <input v-model="query" autofocus class="input" type="search" aria-label="搜索搭档" placeholder="搜索搭档名称或形态" />
          <button type="button" class="btn" :aria-pressed="draft === -1" @click="draft = -1">
            {{ draft === -1 ? '✓ ' : '' }}跟随游戏当前搭档
          </button>
          <div :key="query" class="partners">
            <button v-for="ch in matches" :key="ch.character_id" type="button"
              :aria-pressed="draft === ch.character_id" @click="draft = ch.character_id">
              <img loading="lazy" :src="charIconUrl(ch.character_id, ch.is_uncapped)" alt="" />
              {{ ch.name }}<small>Lv.{{ ch.level }}</small>
              <b v-if="draft === ch.character_id">✓</b>
            </button>
            <small v-if="!matches.length">没有匹配的搭档</small>
          </div>
          <footer>
            <button class="btn" type="button" @click="picker?.close()">取消</button>
            <button class="btn btn-primary" type="submit">确认选择</button>
          </footer>
        </form>
      </dialog>
    </section>

    <section class="card">
      <h3 style="margin: 0 0 6px">好友管理 ({{ friends.length }}<template v-if="maxFriend"> / {{ maxFriend }}</template>)</h3>
      <p style="margin: 0 0 12px; color: var(--text-dim); font-size: 0.9rem">
        按好友码添加好友，或删除已有好友；对方也加了你时标记为「互加」。
      </p>
      <div v-if="friendErr" class="alert alert-error">{{ friendErr }}</div>
      <div v-if="friendMsg" role="status" class="alert alert-success">{{ friendMsg }}</div>
      <form style="display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 12px" @submit.prevent="onAddFriend">
        <input v-model="newFriendCode" class="input" style="max-width: 220px" inputmode="numeric" maxlength="9" placeholder="输入 9 位好友码" aria-label="好友码" />
        <button class="btn btn-primary" type="submit" :disabled="friendBusy">{{ friendBusy ? '处理中…' : '添加好友' }}</button>
      </form>
      <LoadingRows v-if="friendsLoading" />
      <div v-else-if="!friends.length" style="color: var(--text-dim); font-size: 0.9rem">还没有好友，输入对方好友码添加吧。</div>
      <div v-else style="display: grid; gap: 8px">
        <div
          v-for="f in friends"
          :key="f.user_id"
          style="display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 8px 12px; border-radius: 8px; background: rgba(255,255,255,0.04)"
        >
          <div style="display: flex; align-items: center; gap: 10px; min-width: 0">
            <img :src="charIconUrl(f.character_id, f.is_char_uncapped)" alt="" style="width: 36px" />
            <div style="font-size: 0.88rem; min-width: 0">
              <strong>{{ f.name }}</strong>
              <span v-if="f.is_mutual" class="mutual-tag">互加</span>
              <div style="color: var(--text-dim); font-size: 0.8rem">
                {{ f.user_code }} ·
                <template v-if="f.ptt_display">PTT {{ f.ptt_display }}</template>
                <template v-else>PTT 已隐藏</template>
              </div>
            </div>
          </div>
          <button class="btn btn-sm" type="button" :disabled="friendBusy" @click="onRemoveFriend(f)">删除</button>
        </div>
      </div>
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
      <LoadingRows v-if="presentsLoading" />
      <div v-else-if="presentErr" class="alert alert-error">{{ presentErr }}</div>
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

      <LoadingRows v-if="sessionsLoading" />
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

<style scoped>
.settings-page { max-width: 960px; margin: 12px auto; display: grid; gap: 18px; overflow-wrap: anywhere; }
.settings-page > *, fieldset { min-width: 0; }
fieldset, h2, h3 { margin: 0; padding: 0; border: none; }
.profile-layout { display: grid; grid-template-columns: 3fr 2fr; gap: 18px 32px; margin-top: 18px; }
.setting-row { display: flex; align-items: center; gap: 12px; padding: 15px 0; }
.setting-row + .setting-row { border-top: 1px solid var(--border); }
.setting-row span { flex: 1; font-weight: 600; }
label { cursor: pointer; }
small { display: block; font-size: .82rem; color: var(--text-dim); font-weight: 400; margin-top: 4px; }
img { width: 52px; aspect-ratio: 1; object-fit: contain; border-radius: 14px; background: #101528; }
.visitor { display: grid; place-items: center; align-content: center; gap: 10px; border: 1px solid var(--border);
  background: radial-gradient(ellipse at top, #41377699, transparent 80%), #101529; border-radius: 16px; padding: 20px; }
.visitor img { width: 88px; border-radius: 50%; box-shadow: 0 0 0 3px #b3a4ff66; }
.visitor strong { font-size: 1.25rem; }
.visitor span { color: var(--text-dim); font-variant-numeric: tabular-nums; }
.save { justify-self: start; }
.mutual-tag { display: inline-block; margin-left: 6px; padding: 1px 7px; border-radius: 999px; font-size: .72rem;
  background: #7952db33; color: #cbb8ff; border: 1px solid #7952db66; vertical-align: 1px; }
dialog { width: min(720px, 94vw); max-height: 95dvh; padding: 0; background: var(--surface, #151a30); color: var(--text);
  border: 1px solid var(--border-strong); border-radius: 20px; box-shadow: var(--shadow); }
dialog::backdrop { background: #06091dcc; backdrop-filter: blur(6px); }
.picker { display: flex; flex-direction: column; max-height: 90dvh; gap: 12px; padding: 20px; }
.picker > :not(.partners) { flex: none; }
.picker header, .picker footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.picker footer { justify-content: flex-end; }
.partners { display: grid; grid-template-columns: repeat(auto-fill,minmax(min(118px,100%),1fr)); gap: 10px;
  overflow-y: auto; overscroll-behavior: contain; padding: 5px; min-height: 96px; }
.partners button { display: flex; flex-direction: column; align-items: center; position: relative; padding: 12px 6px;
  background: var(--surface, #1d2440); color: var(--text); border: 1px solid var(--border); border-radius: 12px; cursor: pointer;
  font-size: .88rem; overflow-wrap: anywhere; }
.partners img { width: 68px; margin-bottom: 8px; }
.partners small { margin-top: auto; padding-top: 5px; }
.partners b { position: absolute; top: 6px; right: 6px; background: #7952db;color:white; width: 22px; line-height: 22px; border-radius: 50%; }
.partners button:hover { border-color: var(--border-strong); }
.picker button[aria-pressed=true] { background: var(--surface, #382f65); border-color: #ac93ff; box-shadow: 0 0 9px #8464ff47; }
@media (max-width: 700px) {
  .profile-layout { grid-template-columns: 100%; gap: 12px; }
  .save { justify-self: stretch; }
  .picker { padding: 12px; }
  .partners { grid-template-columns: repeat(3,minmax(0,1fr)); gap: 6px; }
  .partners img { max-width: 100%; }
  .setting-row { gap: 8px; }
}
</style>
