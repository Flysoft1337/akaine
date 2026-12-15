import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import './styles/portal.css'

createApp(App).use(router).mount('#app')

if ('serviceWorker' in navigator && location.protocol === 'https:') {
  navigator.serviceWorker.register('/sw.js').catch(console.warn)
}
