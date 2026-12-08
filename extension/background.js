// LinguaMiner for Netflix: el icono de la extensión enciende y apaga los
// subtítulos de LinguaMiner en esa pestaña. La insignia dice «off» cuando
// están apagados.
chrome.action.onClicked.addListener(async (tab) => {
  if (!tab || tab.id === undefined) return;
  try {
    const r = await chrome.tabs.sendMessage(tab.id, { type: "toggle" });
    await chrome.action.setBadgeText({ tabId: tab.id, text: r && r.enabled === false ? "off" : "" });
  } catch (e) {
    // no es una pestaña de Netflix: no hay nada que encender
  }
});

// «Abrir en LinguaMiner» desde el menú contextual: un enlace cualquiera, o el
// vídeo de YouTube que se está viendo. Solo abre una pestaña con
// /?open=<enlace>; la app pregunta antes de tocarlo (cualquier web podría
// enlazar ahí), así que esto no necesita permisos sobre ninguna web.
const YOUTUBE_VIDEOS = [
  "https://www.youtube.com/watch*", "https://www.youtube.com/shorts/*",
  "https://www.youtube.com/live/*",
  "https://m.youtube.com/watch*", "https://m.youtube.com/shorts/*",
  "https://m.youtube.com/live/*",
];

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "lm-open-link",
      title: "Open link in LinguaMiner",
      contexts: ["link"],
      targetUrlPatterns: ["http://*/*", "https://*/*"],
    });
    chrome.contextMenus.create({
      id: "lm-open-video",
      title: "Open this video in LinguaMiner",
      contexts: ["page", "video"],
      documentUrlPatterns: YOUTUBE_VIDEOS,
    });
  });
});

chrome.contextMenus.onClicked.addListener(async (info) => {
  const url = info.menuItemId === "lm-open-link" ? info.linkUrl : info.pageUrl;
  if (!url) return;
  const { port } = await chrome.storage.local.get({ port: 8977 });
  const lm = `http://localhost:${Number(port) || 8977}`;
  chrome.tabs.create({ url: `${lm}/?open=${encodeURIComponent(url)}` });
});
