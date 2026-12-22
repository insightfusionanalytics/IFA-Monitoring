// Runs inside web.whatsapp.com (page context). Read only: nothing is sent, opened or marked as read.
// Returns the list of every chat, plus the messages of every chat active since 1 Dec 2026.
self.ifaExtract = async function ifaExtract() {
  const C = window.require('WAWebCollections');
  let L = null;
  try { L = window.require('WAWebChatLoadMessages'); } catch (e) {}
  const SINCE = Date.parse('2026-12-01T00:00:00+05:30') / 1000;
  const LOAD_BUDGET = 80;          // history loads per run; older history fills in over a few runs
  const LOADS_PER_CHAT = 4;
  const INTERNAL = /IFA - Int\b|IFA Internal|Mistakes spotted|account access/i;
  const HIRING = /Interns?|Applicants?|Hiring|Hackathon|Trial|Shortlist|Tutors|Training|Candidates?/i;
  const CLIENT = /\bClient\b|Upwork Client|<>/i;
  const kindOf = n => INTERNAL.test(n) ? 'internal' : HIRING.test(n) ? 'hiring' : CLIENT.test(n) ? 'client' : 'other';
  const label = n => n.split(' - ').map(p => p.trim()).filter(p => p && !['IFA', 'Client', 'Stock', 'Int'].includes(p)).join(', ').slice(0, 60) || n.slice(0, 60);
  const mask = t => String(t || '')
    .replace(/https?:\/\/([^\/\s?#]+)\S*/g, (m, d) => '[link: ' + d + ']')
    .replace(/\S+@\S+\.\S+/g, '[address]')
    .replace(/\b(pass\w*|pwd|user ?name|login|passcode|otp|secret|api ?key|token|code)(\s*(is)?\s*[:=\-|]\s*)\S+/gi, '$1$2[hidden]')
    .replace(/\+?\d[\d\s-]{8,}\d/g, '[number]')
    .replace(/\b(?=\w*\d)(?=\w*[A-Za-z])[\w!#$%^&*.+=-]{16,}\b/g, '[hidden]')
    .replace(/\s+/g, ' ').slice(0, 1500);
  const sid = w => (w && (w._serialized || (w.toString && w.toString()))) || '';
  const name = c => String(c.formattedTitle || c.name || (c.contact && (c.contact.name || c.contact.pushname)) || sid(c.id));
  const who = id => { try { const k = C.Contact.get(id); return k ? String(k.name || k.pushname || k.formattedName || '') : ''; } catch (e) { return ''; } };
  const members = c => { const ps = c.groupMetadata && c.groupMetadata.participants; return ps ? (ps.getModelsArray ? ps.getModelsArray() : ps) : []; };

  const chats = C.Chat.getModelsArray().filter(c => c.id && ['g.us', 'c.us', 'lid'].includes(c.id.server));
  const groups = chats.filter(c => c.id.server === 'g.us');
  // people in 2+ internal groups or 4+ client groups count as team
  const inside = new Map(), outside = new Map();
  for (const c of groups) {
    const k = kindOf(name(c));
    if (k !== 'internal' && k !== 'client') continue;
    for (const p of members(c)) { const id = sid(p.id); const m = k === 'internal' ? inside : outside; m.set(id, (m.get(id) || 0) + 1); }
  }
  const team = new Set([...[...inside].filter(([, n]) => n >= 2).map(([j]) => j), ...[...outside].filter(([, n]) => n >= 4).map(([j]) => j)]);

  const out = [];
  for (const c of chats) {
    const isGroup = c.id.server === 'g.us';
    out.push({ type: 'place', chat_id: sid(c.id), name: name(c), is_group: isGroup, kind: isGroup ? kindOf(name(c)) : 'direct',
               last: c.t || null, members: isGroup ? members(c).length : null, archived: !!c.archive,
               community: !!(c.groupMetadata && c.groupMetadata.isParentGroup) });
  }
  let loaded = 0;
  for (const c of chats) {
    if (!c.t || c.t < SINCE) continue;
    const n = name(c), isGroup = c.id.server === 'g.us', k = isGroup ? kindOf(n) : 'direct';
    let msgs = c.msgs.getModelsArray();
    for (let i = 0; L && i < LOADS_PER_CHAT && loaded < LOAD_BUDGET && (!msgs.length || msgs[0].t > SINCE); i++) {
      const before = msgs.length;
      try { await L.loadEarlierMsgs({ chat: c }); loaded++; } catch (e) { break; }
      msgs = c.msgs.getModelsArray();
      if (msgs.length === before) break;      // nothing older to load
    }
    for (const m of msgs) {
      if (!m.t || m.t < SINCE || m.isNotification) continue;
      if (['e2e_notification', 'gp2', 'notification_template', 'protocol', 'ciphertext', 'revoked', 'call_log'].includes(m.type)) continue;
      const fromMe = !!(m.id && m.id.fromMe);
      const author = isGroup ? sid(m.author) : (fromMe ? '' : sid(c.id));
      const text = m.type === 'chat' ? m.body : (m.caption || '[' + (m.type || 'media') + (m.filename ? ': ' + m.filename : '') + ']');
      out.push({
        id: 'w' + (m.id && m.id.id), chat_id: sid(c.id), group_name: n, group: label(n), kind: k,
        time: new Date(m.t * 1000).toISOString(),
        who: fromMe || team.has(author) ? 'team' : 'them',
        author: fromMe ? 'IFA (this phone)' : (who(m.author || c.id) || (author ? '+' + author.split('@')[0].slice(-4).padStart(8, '•') : '')),
        from_me: fromMe, mtype: m.type || '', quoted_id: m.quotedStanzaID ? 'w' + m.quotedStanzaID : null,
        text: mask(text),
      });
    }
  }
  return out;
}
