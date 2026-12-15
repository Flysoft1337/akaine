// Keep account pages and score data out of service worker storage.
self.addEventListener('fetch', event => {
  const { request } = event
  const url = new URL(request.url)
  if (request.mode !== 'navigate' || url.origin !== self.location.origin || url.pathname.startsWith('/portal/')) return
  event.respondWith(fetch(request).catch(() => new Response(
    '<meta name="viewport" content="width=device-width"><title>Arclight</title><h2>Arclight</h2><p>网络已断开，恢复后请刷新。</p><a href="/">返回首页</a>',
    { headers: { 'Content-Type': 'text/html;charset=utf-8', 'Cache-Control':'no-store' } }
  )))
})
