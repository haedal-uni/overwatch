// 홈 화면 설치용 서비스 워커: 아무것도 저장하지 않아 배포하면 바로 새 화면이 나온다.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (e) => {
  if (e.request.mode !== "navigate") return;
  e.respondWith(
    fetch(e.request).catch(() => new Response(
      '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
      '<body style="font-family:sans-serif;text-align:center;padding:30vh 24px;color:#16233b">인터넷 연결을 확인하고 다시 열어 주세요.</body>',
      { headers: { "Content-Type": "text/html; charset=utf-8" } }
    ))
  );
});

// 홈 화면 알림: 받은 문장을 제목으로 보여 주고, 누르면 정해진 화면을 연다.
self.addEventListener("push", (e) => {
  if (!e.data) return;
  const data = e.data.json();
  e.waitUntil(self.registration.showNotification(data.title, { icon: "/pwa/icon-192.png", data: { url: data.url } }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || "/", self.location.origin);
  if (url.origin !== self.location.origin) return;
  e.waitUntil(self.clients.openWindow(url.href));
});
