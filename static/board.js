/* Board view of the Not done page. Reads the data already in the page, so grouping, search and opening a card need no reload. */
(function () {
  var D = JSON.parse(document.getElementById('bdata').textContent), $ = function (id) { return document.getElementById(id); };
  var board = $('board'), dlg = $('cd'), body = $('cd-body'), q = $('bq'), fc = $('bcat'), fp = $('bplat');
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var esc = function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); };
  var uniq = function (a) { return a.filter(function (x, i) { return x && a.indexOf(x) === i; }); };
  var AGES = ['Over a week', '3 to 7 days', '1 to 3 days', 'Today'], OLD = 'Old backlog';
  var ageOf = function (h) { return h >= 168 ? AGES[0] : h >= 72 ? AGES[1] : h >= 24 ? AGES[2] : AGES[3]; };
  var by = 'cat', order = [], cur = null, closing = null, trail = {}, last = null;
  try { by = localStorage.getItem('bdBy3') || 'cat'; } catch (e) {}
  if (['cat', 'cp', 'who', 'plat', 'age'].indexOf(by) < 0) by = 'cat';

  var K = {};
  D.cards.forEach(function (c) {
    K[c.k] = c;
    c.who = uniq(c.m.map(function (m) { return m.p; })); c.checks = uniq(c.m.map(function (m) { return m.c; })); c.ru = {}; c.m.forEach(function (m) { c.ru[m.c] = m.ru; });
    c.h = Math.max.apply(null, c.m.map(function (m) { return m.h; }));
    c.s = Math.min.apply(null, c.m.map(function (m) { return m.s; }));
    c.age = c.m.filter(function (m) { return m.h === c.h; })[0].age; c.moved = c.m.filter(function (m) { return m.mv; }).length;
    c.txt = [c.name, c.place, c.cat, c.lab, D.plat[c.p], c.asg, c.who.join(' '), c.checks.join(' ')].concat(c.m.map(function (m) { return m.t + ' ' + m.d + ' ' + m.e + ' ' + m.n + ' ' + m.id2 + ' ' + m.rule; })).join(' ').toLowerCase();
  });

  var SHORT = { 'Project Management': 'PM', 'Management Tasks': 'Management', 'Product Development': 'Product', 'Finance & Legal': 'Finance' };
  function sc(c) { return SHORT[c] || c || 'Unsorted'; }
  function cp(c) { return sc(c.cat) + ' \u00b7 ' + D.plat[c.p]; }           /* the same column names as on Todoist */
  function isOld(n) { return n.indexOf(OLD) === 0; }
  function colsOf(c) { return c.old ? [by === 'cp' ? OLD + ' \u00b7 ' + cp(c) : OLD] : by === 'cp' ? [cp(c)] : by === 'cat' ? [c.cat] : by === 'who' ? c.who : by === 'plat' ? [D.plat[c.p]] : [ageOf(c.h)]; }
  function countIn(c, col) { return by === 'who' && !c.old ? c.m.filter(function (m) { return m.p === col; }).length : c.m.length; }
  function when(c) { return c.h < 24 ? 'today' : c.h < 48 ? '1 day' : c.age; }

  /* your own order inside a column: kept in this browser, per grouping and column; cards you never moved stay oldest first, above the ones you placed */
  var ord = {}; try { ord = JSON.parse(localStorage.getItem('bdOrd') || '{}') || {}; } catch (e) {}
  function oid(col) { return by + '|' + col; }
  function sortCol(list, col) {
    var o = ord[oid(col)]; list.sort(function (a, b) { return a.s - b.s || (a.name.toLowerCase() < b.name.toLowerCase() ? -1 : a.name.toLowerCase() > b.name.toLowerCase() ? 1 : a.k < b.k ? -1 : 1); });
    if (o) list = list.filter(function (c) { return o.indexOf(c.k) < 0; }).concat(list.filter(function (c) { return o.indexOf(c.k) >= 0; }).sort(function (a, b) { return o.indexOf(a.k) - o.indexOf(b.k); }));
    return by === 'cat' ? list.map(function (c, i) { return [partNo(c), i, c]; }).sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; }).map(function (x) { return x[2]; }) : list;
  }

  /* 28 Dec: a category column shows its platforms one after the other, with the same names and numbers as the columns of that board on Todoist */
  var PL = Object.keys(D.plat);
  function part(c) { return c.old ? cp(c) : D.plat[c.p]; }
  function partNo(c) { return (c.old ? (D.cats.indexOf(c.cat) + 1) * 10 : 0) + PL.indexOf(c.p); }
  function cardsHtml(list, n) {
    var seen = ''; return list.map(function (c) {
      var p = part(c), h = ''; if (by === 'cat' && p !== seen) { seen = p; h = '<div class="k-ph">' + esc(p) + '<b>' + list.filter(function (x) { return part(x) === p; }).length + '</b></div>'; }
      return h + cardHtml(c, n); }).join('');
  }
  function saveOrd() { try { localStorage.setItem('bdOrd', JSON.stringify(ord)); } catch (e) {} }

  var CLOCK = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><path d="M12 7.5V12l3 2"/></svg>';
  function face(n) {
    if (n === D.none) return '<i class="kc-f none">?</i>';
    var w = n.split(/\s+/), h = 0, i; for (i = 0; i < n.length; i++) h = (h * 31 + n.charCodeAt(i)) % 6;
    return '<i class="kc-f f' + h + '">' + esc((w[0][0] + (w.length > 1 ? w[w.length - 1][0] : '')).toUpperCase()) + '</i>';
  }
  function faces(c) {
    var t = 'Whose miss: ' + c.who.join(', ');
    return '<span class="kc-fs" role="img" title="' + esc(t) + '" aria-label="' + esc(t) + '">' + c.who.slice(0, 2).map(face).join('') + (c.who.length > 2 ? '<i class="kc-f more">+' + (c.who.length - 2) + '</i>' : '') + '</span>';
  }

  function brief(t) {             /* the card has one line for this; the popup shows the full words */
    return t.replace(/\d{4}-(\d\d)-(\d\d)/g, function (x) { return day(x).slice(0, -5); }).replace(' (repeating card)', '').replace(/ for \d+ day\(s\)$/, '');
  }

  function cardHtml(c, col) {
    var n = countIn(c, col), late = !c.old && c.h >= 72;
    var what = c.m.length === 1 ? brief(c.m[0].t) : n < c.m.length ? n + ' of ' + c.m.length + ' misses' : n + ' misses';
    var where = c.p === 'todoist' ? c.pn : D.plat[c.p];      /* title, one grey line, one line of facts: the rest is in the popup */
    return '<button type="button" class="kc" data-k="' + esc(c.k) + '"><span class="kc-main"><span class="kc-name">' + esc(c.name) + '</span><span class="kc-sub">' + esc(where) + '</span></span>' + faces(c) +
      '<span class="kc-facts"><span class="kc-age' + (late ? ' late' : '') + '">' + CLOCK + esc(when(c)) + '</span><span class="kc-what">' + esc(what) + '</span></span></button>';
  }

  function draw() {
    var s = q.value.trim().toLowerCase(), cols = {}, names;
    var hit = D.cards.filter(function (c) { return (!s || c.txt.indexOf(s) >= 0) && (!fc.value || c.cat === fc.value) && (!fp.value || c.p === fp.value); });
    hit.forEach(function (c) { colsOf(c).forEach(function (n) { (cols[n] = cols[n] || { n: 0, c: [] }).c.push(c); cols[n].n += countIn(c, n); }); });
    if (by === 'cat' && !s && !fc.value && !fp.value) D.cats.forEach(function (n) { cols[n] = cols[n] || { n: 0, c: [] }; });       /* every category is shown, as on Todoist */
    names = Object.keys(cols).filter(function (n) { return !isOld(n); });
    var plats = Object.keys(D.plat).map(function (p) { return D.plat[p]; });
    var both = [].concat.apply([], D.cats.map(function (c) { return plats.map(function (p) { return sc(c) + ' \u00b7 ' + p; }); }));
    var fixed = by === 'cp' ? both : by === 'cat' ? D.cats : by === 'plat' ? Object.keys(D.plat).map(function (p) { return D.plat[p]; }) : by === 'age' ? AGES : null;
    names.sort(fixed ? function (a, b) { return fixed.indexOf(a) - fixed.indexOf(b); } : function (a, b) { return cols[b].c.length - cols[a].c.length || cols[b].n - cols[a].n || (a < b ? -1 : 1); });
    names = names.concat(Object.keys(cols).filter(isOld).sort(function (a, b) { return both.indexOf(a.slice(OLD.length + 3)) - both.indexOf(b.slice(OLD.length + 3)); }));
    order = [];
    board.innerHTML = names.map(function (n) {
      var list = sortCol(cols[n].c, n);
      list.forEach(function (c) { if (order.indexOf(c.k) < 0) order.push(c.k); });
      return '<section data-col="' + esc(n) + '" class="kcol' + (isOld(n) ? ' old' : '') + '" aria-label="' + esc(n) + '"><header><h2>' + esc(n) + '</h2><b>' + list.length + '</b>' + (isOld(n) || !cols[n].n ? '' : '<small class="k-mi">' + cols[n].n + (cols[n].n === 1 ? ' miss' : ' misses') + '</small>') +
        (isOld(n) ? '<small>not counted</small>' : '') + (ord[oid(n)] ? '<button type="button" class="k-reset" title="Put this column back to oldest first">Reset order</button>' : '') + (n.indexOf('Unsorted') === 0 && D.admin && list.length ? '<a href="/sort">Sort them</a>' : '') + '</header><div class="kcards">' + (cardsHtml(list, n) || '<p class="k-none">' + (D.checked.indexOf(n) >= 0 ? 'Nothing open here.' : 'Nothing in this category is checked yet.') + '</p>') + '</div></section>';
    }).join('') || '<div class="bd-empty">Nothing matches. Clear the search or the filters to see every card.</div>';
    cancelAnimationFrame(glide); board.scrollLeft = 0;
    var zero = fixed && by !== 'age' && by !== 'cp' && !s && !fc.value && !fp.value ? fixed.filter(function (n) { return !cols[n] && n !== 'Unsorted'; }) : [];
    if (zero.length && names.length) board.insertAdjacentHTML('beforeend', '<div class="bd-zero" id="bnone"><b>Nothing not done in</b>' + zero.map(function (n) { return '<span>' + esc(n) + '</span>'; }).join('') + '</div>');
    var nf = (fc.value ? 1 : 0) + (fp.value ? 1 : 0);
    $('bdlab').textContent = 'Group: ' + { cat: 'Category', cp: 'Category and platform', who: 'Person', plat: 'Platform', age: 'Age' }[by] + (nf ? ' · ' + (fc.value && fp.value ? fc.value + ', ' + D.plat[fp.value] : fc.value || D.plat[fp.value]) : '');
    $('bdisp').classList.toggle('on', !!nf);
    document.querySelectorAll('[data-by]').forEach(function (b) { var on = b.dataset.by === by; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); });
  }

  function get(c) {              /* messages, activity and the other checks: asked for on hover, so they are usually there on click */
    var id = c.m[0].id;
    return trail[c.k] || (trail[c.k] = fetch('/card?id=' + encodeURIComponent(id), { credentials: 'same-origin' }).then(function (r) { if (!r.ok || r.redirected) throw 0; return r.text(); })
      .catch(function () { delete trail[c.k]; return '<p class="mut">The rest could not be loaded. Close and open the card to try again.</p>'; }));
  }
  function day(d) { var x = d.split('-'); return +x[2] + ' ' + ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][x[1] - 1] + ' ' + x[0]; }

  function ruleTag(id, url) { return url ? '<a class="flag cd-ck" target="_blank" rel="noopener" title="Open the rule in Todoist" href="' + esc(url) + '">' + esc(id) + '</a>' : '<span class="flag cd-ck">' + esc(id) + '</span>'; }

  function fill(c) {
    var grp = '/group?name=' + encodeURIComponent(c.place), chat = c.p === 'whatsapp' || c.p === 'telegram', many = uniq(c.m.map(function (m) { return m.l; })).length > 1;
    var src = { todoist: 'Todoist', upwork: 'Upwork', crm: 'Todoist' }[c.p] || D.plat[c.p];
    $('cd-where').textContent = uniq([c.cat, D.plat[c.p], c.p === 'todoist' ? c.pn : '']).join(' / ');
    var i = order.indexOf(c.k); $('cd-pos').textContent = i < 0 ? '' : (i + 1) + ' of ' + order.length;
    var nums = uniq(c.m.map(function (m) { return m.num; }));
    var side = [['Number', esc(nums.join(', '))], ['Whose miss', esc(c.who.join(', '))], ['Open for', esc(when(c) === 'today' ? 'Since today' : when(c))], ['Category', esc(c.cat)], ['Platform', esc(D.plat[c.p])],
      [c.p === 'todoist' ? 'Project' : c.p === 'crm' ? 'Client' : c.p === 'upwork' ? 'Room' : 'Chat', '<a href="' + esc(grp) + '">' + esc(c.pn) + '</a>'], ['Label', esc(c.lab)],
      ['Column', esc(c.col)], ['Assigned to', c.tid ? esc(c.asg || 'Nobody') : ''], ['Due date', c.tid ? (c.due ? esc(day(c.due)) + (c.rec ? ' (repeats)' : '') : 'No date') : ''],
      ['What closes it', c.old ? 'It leaves this list once the card is done or gets a new date.' : 'It closes by itself, within 30 minutes of the work being done.']];
    body.innerHTML = '<div class="cd-main"><h2 id="cd-t">' + esc(c.name) + '</h2><div class="flags"><span class="flag f-ink">' + (c.old ? 'Old backlog, not counted' : c.m.length === 1 ? '1 miss' : c.m.length + ' misses') + '</span>' +
      (c.moved > 1 ? '<span class="flag f-red">Date moved ' + c.moved + ' times</span>' : '') + (c.dup ? '<span class="flag f-red">Duplicate card on this board</span>' : '') +
      c.checks.map(function (t) { return ruleTag(t, c.ru[t]); }).join('') + '</div>' + (c.dup ? '<p class="mut small cd-dup">' + esc(c.dup) + '.</p>' : '') +
      '<section><h3>What was missed</h3>' + c.m.map(function (m) {
        return '<div class="cd-miss"><div class="cd-mt">' + ruleTag(m.id2, m.ru) + '<span class="mut small">Since ' + esc(m.at) + ' (' + esc(m.age) + ')</span></div><b class="cd-mn">' + esc(m.t) + '</b>' +
          (m.d ? '<p>' + esc(m.d) + '</p>' : '') + (m.e ? '<div class="quote">' + esc(m.e) + '</div>' : '') + (m.rule ? '<div class="cd-rule"><b>Rule ' + esc(m.c) + '</b> ' + esc(m.rule) + (m.rl ? '<span class="mut"> · time limit: ' + esc(m.rl.replace(' (version 1)', '')) + '</span>' : '') +
            (m.rw ? '<div class="mut">' + esc(m.rw) + (m.n ? ' · ' + esc(m.n) + ' in the V1 sheet' : '') + '</div>' : '') + (m.rn ? '<div class="mut">' + esc(m.rn) + '</div>' : '') + (m.ru ? '<a target="_blank" rel="noopener" href="' + esc(m.ru) + '">Open the rule in Todoist</a>' : '') + '</div>' : '') +
          '<p class="small">Whose miss: <b' + (m.o === D.none ? ' class="warn"' : '') + '>' + esc(m.o) + '</b>' + (m.w ? '<span class="mut">. ' + esc(m.w) + '</span>' : '') + '</p>' +
          (D.admin || (many && m.l) ? '<div class="cd-act">' + (many && m.l ? '<a class="btn sm ghost" target="_blank" rel="noopener" href="' + esc(m.l) + '">Open in ' + src + '</a>' : '') +
          (D.admin ? '<a class="btn sm ghost" href="/why?id=' + encodeURIComponent(m.id) + '">Full trail</a><button type="button" class="btn sm ghost" data-wrong="' + esc(m.id) + '">Wrong flag</button>' : '') + '</div>' : '') + '</div>';
      }).join('') + '</section><div id="cd-more">' + (D.admin ? '<div class="cd-load"><i></i><i></i><i></i></div>' : '') + '</div></div>' +
      '<aside class="cd-side">' + (c.link ? '<a class="btn cd-open" target="_blank" rel="noopener" href="' + esc(c.link) + '">Open in ' + src + '</a>' : '') +
      (chat || !c.link ? '<a class="btn cd-open" href="' + esc(grp) + '">See ' + (chat ? 'this chat' : 'everything on this') + '</a>' : '') +
      '<dl>' + side.filter(function (r) { return r[1]; }).map(function (r) { return '<div><dt>' + r[0] + '</dt><dd>' + r[1] + '</dd></div>'; }).join('') + '</dl></aside>';
    body.scrollTop = 0;
    if (D.admin) get(c).then(function (html) {
      if (cur !== c.k) return;
      var more = $('cd-more'); more.innerHTML = html;
      if (!calm && more.animate) more.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 180, easing: 'ease-out' });
    });
  }

  function open(k) {
    var c = K[k]; if (!c) return;
    var fresh = !dlg.open; clearTimeout(closing); cur = k; fill(c);
    history.replaceState(null, '', location.pathname + location.search + '#' + encodeURIComponent(k));
    if (fresh) {
      var bar = window.innerWidth - document.documentElement.clientWidth;
      document.documentElement.style.overflow = 'hidden'; if (bar) document.body.style.paddingRight = bar + 'px';
      dlg.showModal(); body.focus({ preventScroll: true }); void dlg.offsetWidth;
    } else if (!dlg.classList.contains('in')) { /* reopened while it was closing */ }
    else if (!calm && body.animate) body.animate([{ opacity: 0, transform: 'translateY(6px)' }, { opacity: 1, transform: 'none' }], { duration: 170, easing: 'ease-out' });
    dlg.classList.add('in');
  }
  function close() {
    if (!dlg.open || !dlg.classList.contains('in')) return;
    dlg.classList.remove('in');
    history.replaceState(null, '', location.pathname + location.search);
    closing = setTimeout(function () {
      dlg.close(); cur = null; document.documentElement.style.overflow = ''; document.body.style.paddingRight = '';
      var b = last; requestAnimationFrame(function () { if (b && !dlg.open && document.contains(b)) { b.scrollIntoView({ block: 'nearest', inline: 'nearest' }); b.focus({ preventScroll: true }); } });
    }, calm ? 0 : 190);
  }
  function step(n) {
    if (!order.length) return;
    var i = order.indexOf(cur); open(order[(i + n + order.length) % order.length]);
    last = Array.prototype.filter.call(board.querySelectorAll('.kc'), function (b) { return b.dataset.k === cur; })[0] || last;
  }

  /* ---- moving things, the way Todoist does it: drag empty space to move the board, drag a card to move the card ---- */
  var drag = null, eat = false, glide = 0, toastT;
  function toast(t) { var e = $('btoast'); e.textContent = t; e.classList.add('in'); clearTimeout(toastT); toastT = setTimeout(function () { e.classList.remove('in'); }, 3200); }
  function lift(d, e) {
    var r = d.card.getBoundingClientRect(), g = d.card.cloneNode(true);
    d.on = true; d.dx = d.x - r.left; d.dy = d.y - r.top; d.list = d.card.parentNode; d.next0 = d.card.nextElementSibling;
    g.className = 'kc kc-ghost'; g.removeAttribute('data-k'); g.setAttribute('aria-hidden', 'true'); g.style.width = r.width + 'px'; g.style.height = r.height + 'px';
    document.body.appendChild(g); d.ghost = g; place(d, e.clientX, e.clientY); void g.offsetWidth; g.classList.add('up');
    d.card.classList.add('kc-gap'); board.classList.add('moving'); clearTimeout(hov);
  }
  function place(d, x, y) { d.px = x; d.py = y; d.ghost.style.translate = (x - d.dx) + 'px ' + (y - d.dy) + 'px'; }
  function slot(d) {              /* open the gap where the card would land; the other cards slide out of the way */
    var L = d.list.getBoundingClientRect(); if (d.px < L.left - 20 || d.px > L.right + 20) return;
    var y = d.py - d.dy + d.card.offsetHeight / 2 - L.top + d.list.scrollTop, before = null, kids = d.list.children, i, k;
    for (i = 0; i < kids.length; i++) { k = kids[i]; if (k !== d.card && y < k.offsetTop + k.offsetHeight / 2) { before = k; break; } }
    if (before === d.card.nextElementSibling) return;
    var old = []; for (i = 0; i < kids.length; i++) old.push([kids[i], kids[i].offsetTop]);
    d.list.insertBefore(d.card, before);
    if (!calm) old.forEach(function (o) { var m = o[1] - o[0].offsetTop; if (m && o[0] !== d.card && Math.abs(o[0].offsetTop - d.list.scrollTop) < 1600) o[0].animate([{ transform: 'translateY(' + m + 'px)' }, { transform: 'none' }], { duration: 170, easing: 'cubic-bezier(.2,.8,.2,1)' }); });
  }
  function edge() {               /* near an edge, the board or the column keeps moving */
    var d = drag; if (!d || !d.on) return;
    var B = board.getBoundingClientRect(), L = d.list.getBoundingClientRect(), v = function (n) { return Math.max(0, Math.min(1, n / 70)) * 15; };
    board.scrollLeft += v(d.px - (B.right - 70)) - v(B.left + 70 - d.px);
    if (d.px > L.left - 20 && d.px < L.right + 20) { d.list.scrollTop += v(d.py - (L.bottom - 70)) - v(L.top + 50 - d.py); slot(d); }
    d.raf = requestAnimationFrame(edge);
  }
  function drop(d, keep) {
    var L = d.list.getBoundingClientRect(), home = d.px >= L.left - 20 && d.px <= L.right + 20, col = d.list.parentNode.dataset.col, k = d.card.dataset.k;
    if (!keep || !home) { d.list.insertBefore(d.card, d.next0 && d.next0.parentNode === d.list ? d.next0 : null); }
    else if (d.card.nextElementSibling !== d.next0) {
      var all = sortCol(D.cards.filter(function (c) { return colsOf(c).indexOf(col) >= 0; }), col).map(function (c) { return c.k; }).filter(function (x) { return x !== k; });
      var p = d.card.previousElementSibling, n = d.card.nextElementSibling;
      while (p && !p.dataset.k) p = p.previousElementSibling; while (n && !n.dataset.k) n = n.nextElementSibling;
      all.splice(p ? all.indexOf(p.dataset.k) + 1 : n ? all.indexOf(n.dataset.k) : 0, 0, k);
      var isNew = !ord[oid(col)]; ord[oid(col)] = all; saveOrd();
      if (isNew) { var b = document.createElement('button'); b.type = 'button'; b.className = 'k-reset'; b.textContent = 'Reset order'; b.title = 'Put this column back to oldest first'; d.list.previousElementSibling.querySelector('b').after(b); }
    }
    if (keep && !home && document.elementFromPoint(d.px, d.py) && document.elementFromPoint(d.px, d.py).closest('.kcol')) toast('It stays in ' + col + '. A card leaves by itself once the work is done.');
    order = uniq(Array.prototype.map.call(board.querySelectorAll('.kc'), function (b) { return b.dataset.k; }));
    var r = d.card.getBoundingClientRect(), g = d.ghost, done = function () { g.remove(); d.card.classList.remove('kc-gap');
      if (by === 'cat' && !drag) { var x = board.scrollLeft, y = d.list.scrollTop, i = Array.prototype.indexOf.call(board.children, d.list.parentNode); draw(); board.scrollLeft = x; if (board.children[i]) board.children[i].querySelector('.kcards').scrollTop = y; } };
    board.classList.remove('moving'); g.classList.remove('up'); g.classList.add('home'); g.style.translate = r.left + 'px ' + r.top + 'px';
    setTimeout(done, calm ? 0 : 210);
  }
  function end(e, keep) {
    var d = drag; if (!d) return; drag = null; cancelAnimationFrame(d.raf);
    window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); window.removeEventListener('pointercancel', stop); window.removeEventListener('blur', stop);
    document.documentElement.classList.remove('grabbing');
    if (!d.on) return;
    eat = true; setTimeout(function () { eat = false; }, 0);
    if (d.card) return drop(d, keep);
    var v = d.v; if (calm || performance.now() - d.t > 60) return;       /* let go while moving: the board glides to a stop */
    (function go() { if (Math.abs(v) < .4) return; board.scrollLeft -= v; v *= .93; glide = requestAnimationFrame(go); })();
  }
  function move(e) {
    var d = drag, dx = e.clientX - d.x, dy = e.clientY - d.y;
    if (!d.on) {
      if (Math.abs(dx) < 5 && Math.abs(dy) < 5) return;
      document.documentElement.classList.add('grabbing');
      if (d.card) { lift(d, e); d.raf = requestAnimationFrame(edge); } else d.on = true;
    }
    e.preventDefault();
    if (d.card) { place(d, e.clientX, e.clientY); return; }
    var now = performance.now(), step_ = e.clientX - d.lx; board.scrollLeft = d.s - dx;
    d.v = d.v * .4 + step_ * (16 / Math.max(8, now - d.t)) * .6; d.t = now; d.lx = e.clientX;
  }
  function up(e) { end(e, true); }
  function stop(e) { end(e, false); }
  board.addEventListener('pointerdown', function (e) {
    cancelAnimationFrame(glide);
    if (e.pointerType !== 'mouse' || e.button || e.target.closest('a, .k-reset')) return;       /* fingers and trackpads already scroll by themselves */
    var card = e.target.closest('.kc'), r = e.target.getBoundingClientRect();
    if (!card && (e.clientX > r.left + e.target.clientLeft + e.target.clientWidth || e.clientY > r.top + e.target.clientTop + e.target.clientHeight) && e.target.matches('.board, .kcards')) return;   /* the scrollbars */
    if (!card) e.preventDefault();
    drag = { card: card, x: e.clientX, y: e.clientY, lx: e.clientX, s: board.scrollLeft, v: 0, t: performance.now() };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up); window.addEventListener('pointercancel', stop); window.addEventListener('blur', stop);
  });
  /* ---- sideways: trackpad and Shift + wheel scroll natively; arrows at the edges and the arrow keys go column by column ---- */
  var wrap = $('bwrap'), aim = null, aimT;
  function ends() { var x = board.scrollLeft, m = board.scrollWidth - board.clientWidth; wrap.classList.toggle('more-l', x > 4); wrap.classList.toggle('more-r', x < m - 4); }
  function go(n) {                /* aim remembers where a running scroll is heading, so quick presses add up */
    cancelAnimationFrame(glide);
    var c = board.querySelectorAll('.kcol'); if (!c.length) return;
    var w = c.length > 1 ? c[1].offsetLeft - c[0].offsetLeft : c[0].offsetWidth, m = board.scrollWidth - board.clientWidth, from = aim === null ? board.scrollLeft : aim;
    aim = Math.max(0, Math.min(m, Math.abs(n) === 99 ? (n < 0 ? 0 : m) : (n > 0 ? Math.floor(from / w + .02) + 1 : Math.ceil(from / w - .02) - 1) * w));
    board.scrollTo({ left: aim, behavior: calm ? 'auto' : 'smooth' }); clearTimeout(aimT); aimT = setTimeout(function () { aim = null; }, 700);
  }
  board.addEventListener('scroll', ends, { passive: true }); window.addEventListener('resize', ends);
  if (window.ResizeObserver) new ResizeObserver(ends).observe(board);
  board.addEventListener('wheel', function (e) {
    cancelAnimationFrame(glide); aim = null;
    if (!e.deltaX && e.deltaY && !e.shiftKey && !e.ctrlKey && e.target.closest('.kcol > header')) { e.preventDefault(); board.scrollLeft += e.deltaY * (e.deltaMode ? 30 : 1); }      /* a plain mouse wheel over the column titles moves sideways */
  }, { passive: false });
  wrap.addEventListener('click', function (e) { var b = e.target.closest('.bd-go'); if (b) go(b.classList.contains('r') ? 1 : -1); });
  document.addEventListener('keydown', function (e) {
    var n = { ArrowRight: 1, ArrowLeft: -1, End: 99, Home: -99 }[e.key];
    if (!n || e.ctrlKey || e.metaKey || e.altKey || drag || dlg.open || $('bdisp').open || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    e.preventDefault(); go(n);
  });
  board.addEventListener('dragstart', function (e) { e.preventDefault(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && drag) stop(e); });
  window.addEventListener('click', function (e) { if (eat) { e.preventDefault(); e.stopPropagation(); eat = false; } }, true);
  board.addEventListener('click', function (e) { var r = e.target.closest('.k-reset'); if (r) { delete ord[oid(r.closest('.kcol').dataset.col)]; saveOrd(); var x = board.scrollLeft; draw(); board.scrollLeft = x; } });

  board.addEventListener('click', function (e) { var b = e.target.closest('.kc'); if (b) { last = b; open(b.dataset.k); } });
  body.addEventListener('click', function (e) {      /* Wrong flag: name and reason, then it leaves the count; the list and the way back are on /wrong */
    var b = e.target.closest('[data-wrong]'); if (!b) return;
    var act = b.closest('.cd-act'), f = act.nextElementSibling; if (f && f.className === 'cd-wr') { f.remove(); return; }
    var me = ''; try { me = localStorage.getItem('ifaMe') || ''; } catch (x) {}
    act.insertAdjacentHTML('afterend', '<form class="cd-wr" method="post" action="/wrong"><input type="hidden" name="id" value="' + esc(b.dataset.wrong) + '"><select name="by" required aria-label="Your name"><option value="">Your name</option>' +
      D.team.map(function (n) { return '<option' + (n === me ? ' selected' : '') + '>' + esc(n) + '</option>'; }).join('') + '</select><input name="reason" required minlength="3" maxlength="300" placeholder="Why is it wrong?" aria-label="Reason"><button class="btn sm">Mark as wrong</button></form>');
    f = act.nextElementSibling; f.addEventListener('submit', function () { try { localStorage.setItem('ifaMe', f.by.value); } catch (x) {} }); (me ? f.reason : f.by).focus();
  });
  var hov; board.addEventListener('pointerover', function (e) { var b = e.target.closest('.kc'); clearTimeout(hov); if (b && D.admin && !drag) hov = setTimeout(function () { get(K[b.dataset.k]); }, 90); });
  dlg.addEventListener('click', function (e) { var x = e.target.closest('[data-x]'); if (x) x.dataset.x === 'close' ? close() : step(x.dataset.x === 'next' ? 1 : -1); });
  dlg.addEventListener('cancel', function (e) { e.preventDefault(); close(); });
  dlg.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { e.preventDefault(); close(); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); step(1); } else if (e.key === 'ArrowLeft') { e.preventDefault(); step(-1); }
  });
  document.querySelectorAll('[data-by]').forEach(function (b) { b.addEventListener('click', function () { by = b.dataset.by; try { localStorage.setItem('bdBy3', by); } catch (e) {} draw(); }); });
  var dp = $('bdisp');
  document.addEventListener('pointerdown', function (e) { if (dp.open && !dp.contains(e.target)) dp.open = false; });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && dp.open) { dp.open = false; dp.querySelector('summary').focus(); } });
  var t; q.addEventListener('input', function () { clearTimeout(t); t = setTimeout(draw, 120); });
  fc.addEventListener('change', draw); fp.addEventListener('change', draw);
  draw(); ends();
  if (location.hash.length > 1) { try { open(decodeURIComponent(location.hash.slice(1))); } catch (e) {} }
})();
