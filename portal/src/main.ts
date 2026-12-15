import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import './styles/portal.css'

import LoadingRows from './components/LoadingRows.vue'

createApp(App).component('LoadingRows',LoadingRows).use(router).mount('#app')

if ('serviceWorker' in navigator && location.protocol === 'https:') {
  navigator.serviceWorker.register('/sw.js').catch(console.warn)
}
