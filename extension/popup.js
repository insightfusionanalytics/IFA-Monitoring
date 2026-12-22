const box = document.getElementById('s');
function show(st) {
  if (!st) return;
  box.innerHTML = '';
  const a = document.createElement('div'); a.className = st.ok ? 'ok' : 'bad'; a.textContent = st.text;
  const b = document.createElement('div'); b.textContent = 'Last try: ' + new Date(st.at).toLocaleString();
  box.append(a, b);
}
chrome.storage.local.get('status', d => show(d.status));
document.getElementById('go').onclick = () => {
  box.textContent = 'Sending…';
  chrome.runtime.sendMessage('send-now', () => chrome.storage.local.get('status', d => show(d.status)));
};
