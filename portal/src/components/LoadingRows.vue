<template><section role="status" aria-label="加载中">
  <div v-for="n in 3" :key="n" class="skeleton" :style="{height:'24px',margin:'14px 0',width:(105-n*10)+'%'}"></div>
</section></template>
