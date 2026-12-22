// Sends WhatsApp Web group messages to the IFA monitoring app every 30 minutes. Read only.
importScripts('config.js');  // defines IFA_URL and IFA_KEY

const EVERY_MINUTES = 30;

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create('send', { periodInMinutes: EVERY_MINUTES, delayInMinutes: 1 });
});
chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create('send', { periodInMinutes: EVERY_MINUTES, delayInMinutes: 1 });
});
chrome.alarms.onAlarm.addListener(a => { if (a.name === 'send') send(); });
chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg === 'send-now') { send().then(reply); return true; }
});

async function status(s) {
  await chrome.storage.local.set({ status: { ...s, at: new Date().toISOString() } });
  return s;
}

async function readTab(tabId) {
  await chrome.scripting.executeScript({ target: { tabId }, world: 'MAIN', files: ['extract.js'] });
  const [res] = await chrome.scripting.executeScript({
    target: { tabId }, world: 'MAIN',
    func: async () => {
      try {
        if (!document.querySelector('#pane-side')) return { error: 'not-active' };
        if (typeof window.require !== 'function') return { error: 'WhatsApp Web has not finished loading' };
        return { rows: await window.ifaExtract() };
      } catch (e) { return { error: String(e).slice(0, 200) }; }
    },
  });
  return (res && res.result) || { error: 'no answer from the tab' };
}

async function send() {
  const tabs = await chrome.tabs.query({ url: 'https://web.whatsapp.com/*' });
  if (!tabs.length) return status({ ok: false, text: 'WhatsApp Web is not open in Chrome. Open web.whatsapp.com and keep the tab open.' });
  let got = null, lastErr = '';
  for (const t of tabs) {  // WhatsApp Web works in one tab at a time: use the one that shows the chat list
    try {
      const r = await readTab(t.id);
      if (r.rows) { got = r.rows; break; }
      lastErr = r.error === 'not-active' ? 'WhatsApp Web is open but not showing the chat list (signed out, or "Use here" in another tab).' : r.error;
    } catch (e) { lastErr = String(e).slice(0, 150); }
  }
  if (!got) return status({ ok: false, text: lastErr || 'Could not read WhatsApp Web.' });
  if (!got.length) return status({ ok: false, text: 'WhatsApp Web returned no chats.' });
  try {
    const body = got.map(r => JSON.stringify(r)).join('\n') + '\n';
    const r = await fetch(IFA_URL, { method: 'POST', headers: { 'X-Api-Key': IFA_KEY, 'Content-Type': 'text/plain' }, body });
    if (!r.ok) return status({ ok: false, text: `Monitoring app said ${r.status}` });
    const chats = got.filter(x => x.type === 'place').length;
    return status({ ok: true, text: `Sent ${got.length - chats} messages and the list of ${chats} chats.` });
  } catch (e) {
    return status({ ok: false, text: 'Could not reach the monitoring app: ' + String(e).slice(0, 150) });
  }
}
