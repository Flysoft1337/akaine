<template>
  <div class="card" role="status" aria-label="正在加载玩家资料">
    <div class="profile-identity">
      <div class="skeleton avatar avatar-lg"></div>
      <div class="skeleton" style="width: 42%; height: 48px"></div>
    </div>
    <div class="profile-stats" style="margin-top: 20px">
      <div v-for="i in 6" :key="i" class="skeleton" style="height: 78px"></div>
    </div>
  </div>
</template>
