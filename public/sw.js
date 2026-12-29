"use strict";

self.addEventListener("push", function (event) {
  var data = {};
  if (event.data) {
    try {
      data = event.data.json() || {};
    } catch (_err) {
      data = { body: event.data.text() };
    }
  }
  var title = data.title || "Ledger";
  var options = {
    body: data.body || "Open Ledger to view updates.",
    icon: "/icons/icon-192.png",
    badge: "/icons/icon-192.png",
    tag: data.tag || "ledger",
    data: { url: data.url || "/" }
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  var rawUrl = (event.notification.data && event.notification.data.url) || "/";
  var targetUrl;
  try {
    targetUrl = new URL(rawUrl, self.location.origin);
  } catch (_err) {
    targetUrl = new URL("/", self.location.origin);
  }
  if (targetUrl.origin !== self.location.origin) {
    targetUrl = new URL("/", self.location.origin);
  }
  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then(function (clientList) {
        for (var i = 0; i < clientList.length; i++) {
          var client = clientList[i];
          if (client && "focus" in client) {
            if (client.url === targetUrl.href) {
              return client.focus();
            }
            if ("navigate" in client) {
              return client.navigate(targetUrl.href).then(
                function (navigated) {
                  return (navigated || client).focus();
                },
                function () {
                  return client.focus();
                }
              );
            }
            return client.focus();
          }
        }
        return self.clients.openWindow(targetUrl.href);
      })
  );
});
