<script setup lang="ts">
import { ref } from 'vue'
const hash='2704355ad40f9f5499459226347d4a528379e20d0af7d7762e9c4490676be588'
const copied=ref('')
async function copy(){
  try{await navigator.clipboard.writeText(hash);copied.value='已复制'}
  catch{copied.value='请手动复制'}
}
</script>
<template>
  <section class="card release">
    <img src="/assets/arclight-70.png" width="80" height="80" alt="">
    <h1>Arclight <small>7.3.1</small></h1>
    <p>Android · arm64-v8a · 1.19 GiB · rc15</p>
    <div>
      <a class="btn btn-primary" href="https://apk.flysoft.top/Arclight-7.3.1.apk?v=2704355a">下载 APK</a>
      <a class="btn" href="https://47.100.211.146/app/Arclight-7.3.1.apk?v=2704355a">上海备用下载</a>
    </div>
    <p>主线路不可用时可切换备用线路，两条线路只需下载一份。</p>
    <h3>安装说明</h3>
    <p>包名 top.flysoft.arclight。安装后首次启动需联网下载资源，建议使用 Wi-Fi。已有账号请直接登录，新玩家可使用 <router-link to="/join">邀请码注册</router-link>。</p>
    <h3>文件校验 · SHA-256</h3>
    <code>{{ hash }}</code>
    <button class="btn btn-sm" @click="copy">{{ copied || '复制校验值' }}</button>
    <p>文件大小 1,272,161,308 字节 · 校验不一致时请重新下载。</p>
    <router-link to="/status">查看服务状态</router-link>
  </section>
</template>
<style scoped>
.release{max-width:760px;margin:auto;line-height:1.7}
img{border-radius:22px}
p,small{color:var(--text-dim)}
div{display:flex;flex-wrap:wrap;gap:12px}
code{display:block;background:var(--bg);padding:14px;border-radius:12px;overflow-wrap:anywhere;margin-bottom:10px}
</style>
