// pix 手机端 Service Worker: 接收 Web Push 并展示系统通知。
// 作用域 "/"(根路径), 仅做通知展示与点击聚焦, 无敏感逻辑。
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("push", (e) => {
  let p = {};
  try { p = e.data ? e.data.json() : {}; } catch (_) { p = {title: "pix", body: e.data && e.data.text()}; }
  e.waitUntil(self.registration.showNotification(p.title || "pix", {
    body: p.body || "",
    icon: "/icon-192.png",
    badge: "/icon-192.png",
    tag: p.tag || "pix-notify",
    renotify: true,
    vibrate: [150, 80, 150],
    data: {url: p.url || "/"}
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "/";
  e.waitUntil((async () => {
    const list = await self.clients.matchAll({type: "window", includeUncontrolled: true});
    for (const c of list) {
      try { await c.focus(); return; } catch (_) {}
    }
    return self.clients.openWindow(url);
  })());
});
