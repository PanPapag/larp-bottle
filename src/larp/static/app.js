const $ = id => document.getElementById(id);
const set = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
const num = n => Math.round(n).toLocaleString();
const clock = s => new Date(s * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
const secs = s => `${String(Math.floor(s / 3600) % 24).padStart(2, '0')}:${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}`;
const noon = iso => new Date(iso + 'T12:00');
const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const shift = (date, days) => { const d = noon(date); d.setDate(d.getDate() + days); return iso(d); };
const days = n => `${n} ${n === 1 ? 'day' : 'days'}`;
let state, day, picked, dayKey, trendKey, pickerKey;  // picked: the day on show, or undefined for today

const get = async path => { const r = await fetch(path); if (!r.ok) throw new Error(r.status); return r.json(); };
const send = async (path, data, method = 'POST') => {
  const r = await fetch(path, {method, headers: {'Content-Type': 'application/json'}, body: data && JSON.stringify(data)}).catch(() => null);
  refresh();
  return !!r?.ok;
};

function ago(ts) {
  const m = Math.max(0, Math.round((state.now - ts) / 60));
  return m < 1 ? 'just now' : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`;
}
function el(parent, tag, attrs = {}, text) {
  const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text != null) e.textContent = text;
  return parent.appendChild(e);
}
function make(tag, text, attrs = {}) {
  const e = Object.assign(document.createElement(tag), attrs);
  if (text != null) e.textContent = text;
  return e;
}
function tip(text, x, y) {
  const t = $('tip');
  t.hidden = !text;
  if (!text) return;
  t.textContent = text;
  t.style.left = Math.min(Math.max(4, x - t.offsetWidth / 2), innerWidth - t.offsetWidth - 4) + 'px';
  t.style.top = Math.max(4, y - t.offsetHeight - 12) + 'px';
}

// Rings: a 270 degree arc, open at the bottom
const onArc = (cx, cy, r, part) => { const a = (135 + 270 * part) * Math.PI / 180; return [cx + r * Math.cos(a), cy + r * Math.sin(a)]; };
const arc = (cx, cy, r) => { const [a, b] = onArc(cx, cy, r, 0), [c, d] = onArc(cx, cy, r, 1); return `M${a} ${b}A${r} ${r} 0 1 1 ${c} ${d}`; };
function ring(svg, cx, cy, r, width, part) {
  const d = arc(cx, cy, r);
  el(svg, 'path', {d, class: 'ring', 'stroke-width': width});
  return el(svg, 'path', {d, class: 'fill', 'stroke-width': width, pathLength: 100, 'stroke-dasharray': `${100 * Math.min(1, part)} 200`, visibility: part > 0 ? 'visible' : 'hidden'});
}

// Bottle drawing, used large and small
function drawBottle(svg) {
  const id = svg.id + '-body', body = 'M42 62h56v14c0 14 26 20 26 48v174a22 22 0 0 1-22 22H38a22 22 0 0 1-22-22V124c0-28 26-34 26-48z';
  el(el(el(svg, 'defs'), 'clipPath', {id}), 'path', {d: body});
  const inside = el(svg, 'g', {'clip-path': `url(#${id})`});
  el(inside, 'rect', {width: 140, height: 330, class: 'glass'});
  const slosh = el(inside, 'g', {class: 'slosh'});
  const water = el(slosh, 'rect', {x: -400, width: 940, height: 900, y: 330, class: 'water'});
  el(svg, 'path', {d: body, class: 'shell'});
  const lid = el(svg, 'g', {class: 'lid'});
  el(lid, 'rect', {x: 38, y: 24, width: 64, height: 36, rx: 7, class: 'solid'});
  el(lid, 'rect', {x: 84, y: 4, width: 14, height: 24, rx: 5, class: 'solid'});
  el(lid, 'path', {d: 'M40 32H20v14h20', class: 'shell'});
  return {svg, slosh, water};
}
// Only a live, recent reading counts as open
const lidOpen = s => !!(s.linked && s.cap && s.now - s.cap.seen < 8 && !s.cap.closed);
// Likewise the tilt: degrees from upright, negative to the left, or null when it isn't known
const lean = s => { const m = s.motion; return s.linked && m && m.angle != null && s.now - m.seen < 12 ? m.angle * (m.x < 0 ? -1 : 1) : null; };
const big = drawBottle($('bottle')), mini = drawBottle($('mini'));
function pour(b, part, lean) {  // tip the bottle; the surface stays level around the body's centre
  if (Math.abs(lean) <= 5) lean = 0;  // sensor wobble
  const rad = lean * Math.PI / 180, squash = Math.min(1, Math.abs(Math.cos(rad)) + .45 * Math.abs(Math.sin(rad)));
  b.svg.style.transform = `rotate(${lean}deg) scale(${1 - .45 * Math.abs(Math.sin(rad))})`;
  b.slosh.style.transform = `rotate(${-lean}deg)`;
  b.water.style.y = `${198 + (122 - 244 * part) * squash}px`;
}

// Charts
function frame(id, top) {
  const box = $(id), W = box.clientWidth, H = box.clientHeight;
  const step = [100, 250, 500, 1000, 2000].find(s => top / s <= 4) || 5000, max = Math.ceil(top / step) * step;
  box.replaceChildren();
  const svg = el(box, 'svg', {viewBox: `0 0 ${W} ${H}`, role: 'group'});
  const f = {svg, W, H, L: 46, R: W - 14, T: 16, B: H - 24};
  f.y = v => f.B - (f.B - f.T) * v / max;
  for (let v = 0; v <= max; v += step) {
    el(svg, 'line', {x1: f.L, x2: f.R, y1: f.y(v), y2: f.y(v), class: 'grid'});
    el(svg, 'text', {x: f.L - 8, y: f.y(v) + 4, 'text-anchor': 'end'}, num(v));
  }
  return f;
}
function drawDay() {
  const start = new Date(day.date + 'T00:00').getTime() / 1000, today = day.date === state.diary.date;
  const end = today ? state.now : start + 86400;
  let sum = 0;
  const pts = [{ts: start, sum: 0}];
  for (const e of day.entries) if (e.kind === 'drink' && e.counted) pts.push({ts: e.ts, ml: e.ml, sum: sum += e.ml});
  const f = frame('day-chart', Math.max(500, sum * 1.05)), x = t => f.L + (f.R - f.L) * Math.min(1, (t - start) / 86400);
  for (const h of [0, 6, 12, 18, 24]) el(f.svg, 'text', {x: f.L + (f.R - f.L) * h / 24, y: f.H - 6, 'text-anchor': 'middle'}, h);
  let d = `M${x(start)} ${f.y(0)}`;
  for (const p of pts.slice(1)) d += `H${x(p.ts)}V${f.y(p.sum)}`;
  d += `H${x(end)}`;
  el(f.svg, 'path', {class: 'wash', d: `${d}V${f.B}H${f.L}z`});
  el(f.svg, 'path', {class: 'lvl', d});
  const last = pts.length - 1, dot = el(f.svg, 'circle', {r: 5, class: 'dot'});
  let at = last;
  const place = i => { at = i; dot.setAttribute('cx', i === last ? x(end) : x(pts[i].ts)); dot.setAttribute('cy', f.y(pts[i].sum)); };
  place(last);
  if (!last) return;
  const show = i => {
    place(i);
    dot.setAttribute('cx', x(pts[i].ts));
    const b = f.svg.getBoundingClientRect();
    tip(`${num(pts[i].sum)} ml by ${clock(pts[i].ts)} (+${num(pts[i].ml)})`, b.x + x(pts[i].ts), b.y + f.y(pts[i].sum));
  };
  const hide = () => { place(last); tip(); };
  f.svg.setAttribute('tabindex', 0);
  f.svg.setAttribute('aria-label', 'Total drunk through the day. Use the arrow keys to step through drinks.');
  f.svg.onpointermove = e => {
    const px = e.clientX - f.svg.getBoundingClientRect().x;
    show(pts.reduce((best, p, i) => i && Math.abs(x(p.ts) - px) < Math.abs(x(pts[best].ts) - px) ? i : best, 1));
  };
  f.svg.onpointerleave = f.svg.onblur = hide;
  f.svg.onfocus = () => show(Math.max(1, at));
  f.svg.onkeydown = e => {
    const move = {ArrowLeft: -1, ArrowRight: 1}[e.key];
    if (move) { e.preventDefault(); show(Math.min(last, Math.max(1, at + move))); }
  };
}
function drawTrend(list, goal) {
  const f = frame('trend', Math.max(goal, ...list.map(d => d.ml)) * 1.05), band = (f.R - f.L) / list.length, w = Math.min(24, band * .62);
  list.forEach((d, i) => {
    const cx = f.L + band * (i + .5), y = f.y(d.ml), h = f.B - y, r = Math.min(4, h, w / 2);
    const label = `${num(d.ml)} ml, ${noon(d.date).toLocaleDateString([], {weekday: 'short', day: 'numeric', month: 'short'})}`;
    const g = el(f.svg, 'g', {tabindex: 0, role: 'img', 'aria-label': label});
    el(g, 'rect', {x: cx - band / 2, y: f.T, width: band, height: f.B - f.T, fill: 'transparent'});
    if (h > 0) el(g, 'path', {class: 'bar', d: `M${cx - w / 2} ${f.B}V${y + r}q0-${r} ${r}-${r}h${w - 2 * r}q${r} 0 ${r} ${r}V${f.B}z`});
    if ((list.length - 1 - i) % 7 === 0) el(f.svg, 'text', {x: cx, y: f.H - 6, 'text-anchor': 'middle'}, i === list.length - 1 ? 'Today' : noon(d.date).toLocaleDateString([], {day: 'numeric', month: 'short'}));
    const show = () => { const b = f.svg.getBoundingClientRect(); tip(label, b.x + cx, b.y + y); };
    g.onpointerenter = g.onfocus = show;
    g.onpointerleave = g.onblur = () => tip();
  });
  el(f.svg, 'line', {x1: f.L, x2: f.R, y1: f.y(goal), y2: f.y(goal), class: 'goal'});
  el(f.svg, 'text', {x: f.L + 4, y: f.y(goal) - 6}, `Goal ${num(goal)}`);
}

// Home
function renderGoal() {
  const goal = state.diary.goal, today = day.date === state.diary.date, part = day.total / goal, due = state.due;
  const svg = $('gauge');
  if (!svg.fill) { svg.fill = ring(svg, 150, 140, 118, 28, 0); svg.pace = el(svg, 'circle', {r: 7, fill: 'var(--yellow)', stroke: '#1f3a5a', 'stroke-width': 1.5}); }
  svg.fill.setAttribute('stroke-dasharray', `${100 * Math.min(1, part)} 200`);
  svg.fill.setAttribute('visibility', part > 0 ? 'visible' : 'hidden');
  const [x, y] = onArc(150, 140, 118, due);
  svg.pace.setAttribute('cx', x); svg.pace.setAttribute('cy', y);
  svg.pace.setAttribute('visibility', today && part < 1 ? 'visible' : 'hidden');
  set('percent', `${Math.floor(part * 100)}%`);
  set('amount', `${num(day.total)} / ${num(goal)} ml`);
  $('pace').classList.toggle('key', today && part < 1);
  const behind = due * goal - day.total;
  set('pace', part >= 1 ? 'Goal reached' : !today ? `${num(goal - day.total)} ml short of the goal` : behind > 50 ? `${num(behind)} ml behind an even pace` : 'On pace for today');
}
function renderDay() {
  const today = state.diary.date;
  set('date', noon(day.date).toLocaleDateString('en-US', {weekday: 'long', month: 'short', day: 'numeric'}));
  $('week-next').disabled = shift(day.week[0].date, 7) > today;
  const focus = $('week').contains(document.activeElement) ? document.activeElement.dataset.date : null;
  $('week').replaceChildren(...day.week.map(d => {
    const date = noon(d.date), b = make('button', date.toLocaleDateString('en-US', {weekday: 'narrow'}), {disabled: d.date > today, onclick: () => show(d.date)});
    b.dataset.date = d.date;
    b.setAttribute('aria-pressed', d.date === day.date);
    b.setAttribute('aria-label', `${date.toLocaleDateString('en-US', {weekday: 'long', month: 'long', day: 'numeric'})}, ${num(d.ml)} ml`);
    const svg = el(b, 'svg', {viewBox: '0 0 50 48', 'aria-hidden': true});
    ring(svg, 25, 26, 20, 5, d.ml / state.diary.goal);
    el(svg, 'circle', {cx: 25, cy: 26, r: 14, fill: 'none'});
    el(svg, 'text', {x: 25, y: 31}, date.getDate());
    return b;
  }));
  if (focus) $('week').querySelector(`[data-date="${focus}"]`)?.focus();
  $('entries').replaceChildren(...day.entries.toReversed().map(e => {
    const li = make('li', null, {className: e.counted ? '' : 'off'}), what = make('span');
    what.append(make('b', `${e.kind === 'refill' ? '+' : ''}${num(e.ml)} ml`), ` ${e.kind === 'refill' ? 'refill' : e.source === 'manual' ? 'added by hand' : e.counted ? '' : 'not counted'}`);
    li.append(what, make('span', clock(e.ts), {className: 'sub'}));
    if (e.source === 'manual') li.append(make('button', 'Delete', {onclick: () => send(`/api/drinks/${e.id.slice(1)}`, null, 'DELETE')}));
    else if (e.kind === 'drink') li.append(make('button', e.counted ? 'Don’t count' : 'Count', {title: 'Use this for water you poured out', onclick: () => send('/api/count', {ts: e.ts, counted: !e.counted})}));
    return li;
  }));
  if (!day.entries.length) $('entries').append(make('li', 'Nothing yet for this day.', {className: 'sub'}));
}
function show(date) { picked = date === state.diary.date ? undefined : date; dayKey = null; renderHome(); }
async function renderHome() {
  const d = state.diary, want = picked || d.date, key = `${want} ${d.version} ${d.goal}`;
  set('streak', days(d.streak.current));
  set('best', days(d.streak.best));
  set('mini-name', d.name);
  const l = state.level;
  set('mini-level', l?.ml != null ? `${num(l.ml)} ml` : '–');
  set('mini-sub', l?.ml != null ? `left, measured ${ago(l.ts)}` : 'No reading yet');
  set('mini-link', `${state.linked ? '● Live' : state.status === 'not_found' || state.status === 'error' ? '○ Offline' : state.synced_at ? `Synced ${ago(state.synced_at)}` : 'Connecting…'}`);
  pour(mini, l?.ml != null ? l.ml / state.size : 0, lean(state));
  $('mini').classList.toggle('open', lidOpen(state));
  if (key !== dayKey) {
    dayKey = key;
    try { const fresh = await get(`/api/day?date=${want}`); if (dayKey !== key) return; day = fresh; } catch { dayKey = null; return; }
    renderDay();
    tip();
    drawDay();
  }
  if (day) renderGoal();
  const tkey = `${d.version} ${d.goal} ${d.date}`;
  if (tkey !== trendKey) { trendKey = tkey; try { drawTrend(await get('/api/trend'), d.goal); } catch { trendKey = null; } }
}

// Bottle
const STATES = {on: 'Awake', idle: 'Idle', charging: 'Charging', charged: 'Fully charged', hydration_reminder: 'Reminding you',
  battery_low: 'Low on battery', measuring: 'Measuring', locked: 'Locked', fault: 'Reporting a fault', uv_maintenance: 'UV: quick clean',
  uv_normal: 'UV: normal', uv_adventure: 'UV: adventure', uv_interlock: 'UV blocked'};
function renderBottle() {
  const s = state, i = s.info, busy = s.status === 'searching' || s.status === 'syncing', seen = s.synced_at ? `Synced ${ago(s.synced_at)}` : 'Not synced yet';
  set('name', s.diary.name);
  set('status', s.following ? (s.linked ? '● Connected live' : `○ Not connected, retrying… ${seen}`)
    : {starting: 'Starting…', searching: `Looking for the bottle… ${seen}`, syncing: `Reading the bottle… ${seen}`, ok: seen, not_found: `Bottle not found. ${seen}`, error: `Connection failed. ${seen}`}[s.status] || '');
  set('live', s.following ? 'Stop live' : 'Go live');
  $('live').setAttribute('aria-pressed', s.following);
  $('measure').disabled = s.measuring || busy && !s.linked;
  set('measure', $('measure').disabled ? 'Working…' : 'Measure now');

  const l = s.level, pct = l?.ml == null ? 0 : l.ml / s.size;
  set('level', !l ? '–' : l.ml == null ? 'Can’t tell' : `${num(l.ml)} ml`);
  set('level-sub', !l ? '' : l.blocked ? `Something was covering the sensor under the cap ${ago(l.ts)}. Wipe it dry and measure again.`
    : l.ml == null ? `No water surface found ${ago(l.ts)}. It may be empty or tilted.` : `of ${s.size} ml, measured ${ago(l.ts)}${l.checking ? '. Possible refill, waiting for a second reading.' : l.unclear ? '. A later reading was unclear, and looks like a refill.' : ''}`);
  $('refilled').hidden = !(l?.obstructed || l?.unclear);
  const m = s.motion, tilting = lean(s) != null;
  pour(big, pct, lean(s));
  set('tilt', !tilting ? 'Not known' : (m.angle < 15 ? 'Upright' : m.angle < 60 ? 'Tilted' : m.angle < 120 ? 'Lying on its side' : 'Upside down') + (m.moving ? ', moving' : ''));
  set('tilt-sub', !tilting ? (s.following ? '' : 'Go live to follow it.') : m.angle >= 15 ? `${m.angle}° from upright. Stand it upright before measuring.` : '');

  const c = s.cap, fresh = c && s.now - c.seen < 8 && (s.linked || !s.following), moved = s.cap_log.at(-1);
  set('cap', !c || s.following && !fresh ? 'Not known' : c.closed ? '● Closed' : '○ Open');
  set('cap-sub', s.linked ? (moved ? `Since ${clock(moved.ts)}` : '') : c ? `Checked ${ago(c.seen)}` : '');
  if (i.battery != null) {
    set('battery', `${i.battery}%`);
    set('battery-sub', i.state === 'charging' ? 'Charging' : i.state === 'charged' ? 'Fully charged' : i.battery <= 20 ? '⚠ Low, not charging' : 'Not charging');
    set('state', STATES[i.state] || i.state.replaceAll('_', ' '));
    set('state-sub', !s.linked && s.synced_at ? `At last sync, ${clock(s.synced_at)}` : '');
    const r = i.reminder, q = i.quiet;
    set('reminder', r.state ? `Every ${Math.round(r.every / 60)} min` : 'Off');
    set('reminder-sub', r.state ? `${secs(r.start)} to ${secs(r.stop)}${r.state === 2 ? ', adaptive' : ''}` : '');
    set('quiet', q.state ? `${secs(q.start)} to ${secs(q.stop)}` : 'Off');
    set('quiet-sub', q.state === 2 ? 'Automatic' : '');
  }
  const uv = s.uv.filter(u => u.mode !== 'stop'), u = uv.at(-1);
  set('uv', u ? ago(u.ts) : '–');
  set('uv-sub', u ? `${{standard: 'Normal', adventure: 'Adventure', maintenance: 'Quick'}[u.mode] || u.mode} cycle, ${uv.filter(v => v.ts > s.now - 86400).length} in 24 h` : 'None in 7 days');

  const job = s.purifier, active = !!job && (job.phase === 'waiting' || job.phase === 'running'), open = lidOpen(s);
  const mode = {standard: 'Normal', adventure: 'Adventure', maintenance: 'Quick', stop: 'Stop'}[job?.mode];
  set('uv-now', !active && open ? 'Close the cap first' : !job ? '' : job.phase === 'waiting' ? (s.linked ? `${mode}: starting…` : `${mode}: looking for the bottle, up to 45 s…`)
    : job.phase === 'running' ? `${mode} running, ${Math.floor(s.now - job.started)} s` : job.mode === 'stop' ? job.message : `${mode}: ${job.message}`);
  document.querySelectorAll('[data-uv]').forEach(b => { b.disabled = b.dataset.uv === 'stop' ? active && job.stop : active || open; });
}

// Filter
function renderFilter() {
  const f = state.diary.filter;
  $('filter').hidden = !f;
  $('filter-none').hidden = !!f;
  if (!f) return;
  const age = state.now - f.installed, hours = Math.floor(age / 3600);
  set('filter-left', `${Math.floor(f.left * 100)}%`);
  set('filter-say', f.left <= 0 ? 'Time to replace it' : `Replace within ${days(Math.max(1, Math.ceil(f.days - age / 86400)))}`);
  set('filter-volume', `${(f.ml / 1000).toFixed(1)} litres`);
  set('filter-litres', `of ${f.litres} litres`);
  set('filter-age', hours < 1 ? 'Under an hour' : hours < 48 ? `${hours} ${hours === 1 ? 'hour' : 'hours'}` : days(Math.floor(hours / 24)));
  set('filter-kind', f.kind === 'advanced' ? 'Advanced' : 'Essential');
  set('filter-date', `Installed ${new Date(f.installed * 1000).toLocaleDateString('en-US', {month: 'short', day: 'numeric'})}`);
}

// Logs
let logTop = 0, logEnd;
const line = r => {
  const li = make('li'), d = new Date(r.ts * 1000);
  li.append(make('time', `${d.toLocaleDateString([], {day: 'numeric', month: 'short'})} ${d.toLocaleTimeString([], {hour12: false})}`), make('span', r.message, {className: r.level}));
  return li;
};
async function renderLogs(more) {
  const routine = $('routine').checked ? 1 : 0;
  let list;
  try { list = await get(`/api/logs?routine=${routine}${more && logEnd ? `&before=${logEnd}` : ''}`); } catch { return; }
  if (more) { $('log').append(...list.map(line)); }
  else {
    if (logTop && list[0]?.id === logTop) return;
    if (logTop) { $('log').prepend(...list.filter(r => r.id > logTop).map(line)); logTop = list[0]?.id || 0; return; }
    $('log').replaceChildren(...list.map(line));
    logTop = list[0]?.id || 0;
  }
  if (list.length) logEnd = list.at(-1).id;
  $('older').hidden = list.length < 200;
}

// Page shell
const PAGES = ['home', 'bottle', 'logs', 'settings'];
const page = () => PAGES.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'home';
function renderPicker() {
  const key = JSON.stringify(state.found);
  if (key === pickerKey) return;
  pickerKey = key;
  $('found').replaceChildren(...state.found.map(b => {
    const li = make('li');
    li.append(make('span', `${b.name} (signal ${b.signal} dBm)`), make('button', 'This is mine', {onclick: () => send('/api/choose', {bottle: b.name})}));
    return li;
  }));
  if (!state.found.length) $('found').append(make('li', 'Looking for bottles nearby…', {className: 'sub'}));
}
function notice(text) { set('notice', text || ''); $('notice').hidden = !text; }
function render() {
  const s = state, now = page(), picking = !s.bottle && now !== 'logs';
  $('picker').hidden = !picking;
  for (const p of PAGES) {
    $('page-' + p).hidden = picking || p !== now;
    const link = document.querySelector(`nav a[href="#${p}"]`);
    if (p === now) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current');
  }
  const notes = [];
  if (s.bottle) {
    if (s.status === 'not_found') notes.push('Your bottle is out of reach. It may be asleep, too far away or connected to your phone. Tap it to wake it; the app keeps trying.');
    if (s.status === 'error') notes.push(`Bluetooth problem: ${s.error}. Trying again shortly.`);
    if (Math.abs(s.info.clock_offset || 0) > 300) notes.push('The bottle’s clock is wrong, so drink times may be off. Opening the phone app resets it.');
    const vouch = s.level?.obstructed || s.level?.unclear ? ' If you just refilled the bottle, say so on the Bottle page.' : '';
    if (s.level?.obstructed || s.sensor_blocked) notes.push('Drinks from the bottle aren’t being counted: something is on the level sensor. Dry it under the lid, then measure again.' + vouch);
    else if (s.sensor_busy) notes.push((s.measuring ? 'The bottle hasn’t given a clear reading yet, so the level shown is the earlier one. Trying again shortly.' : 'The bottle couldn’t get a clear reading, so the level shown is the earlier one. Stand it upright, wipe under the cap if it’s wet, and try again.') + vouch);
    else if (vouch) notes.push('The bottle’s last reading was unclear, so the level shown is the earlier one.' + vouch);
  }
  if (s.bottle && s.diary.filter?.left === 0) notes.push('Time to replace the filter.');
  notice(notes.join(' '));
  if (picking) return renderPicker();
  if (now === 'home') renderHome();
  if (now === 'bottle') { renderBottle(); renderFilter(); }
  if (now === 'logs') renderLogs();
  if (now === 'settings') {
    set('set-id', s.bottle);
    document.querySelectorAll('[name=notify]').forEach(r => { r.checked = (r.value === 'on') === s.notify; });
    if (!$('settings').contains(document.activeElement) && !$('settings').dirty) { $('set-name').value = s.diary.name; $('set-goal').value = s.diary.goal; }
  }
}
async function refresh() {
  try { state = await get('/api/state'); } catch { notice('The dashboard server isn’t running. Start it with ./larp start in the project folder.'); return; }
  render();
}

addEventListener('hashchange', () => { tip(); dayKey = trendKey = null; $('settings').dirty = false; if (state) render(); });
let sizing;
addEventListener('resize', () => { clearTimeout(sizing); sizing = setTimeout(() => { dayKey = trendKey = null; if (state) render(); }, 150); });
$('week-back').onclick = () => day && show(shift(day.date, -7));
$('week-next').onclick = () => { if (day) { const d = shift(day.date, 7); show(d > state.diary.date ? state.diary.date : d); } };
$('measure').onclick = () => { $('measure').disabled = true; send('/api/measure'); };
$('refilled').onclick = () => send('/api/refilled');
$('live').onclick = () => send('/api/live', {on: !state.following});
$('change').onclick = () => { location.hash = '#home'; send('/api/choose', {bottle: null}); };
document.querySelectorAll('[data-uv]').forEach(b => b.onclick = () => { b.disabled = true; send('/api/uv', {mode: b.dataset.uv}); });
$('routine').onchange = () => { logTop = 0; logEnd = null; renderLogs(); };
$('older').onclick = () => renderLogs(true);
document.querySelectorAll('[name=theme]').forEach(r => {
  r.checked = r.value === (localStorage.theme || 'system');
  r.onchange = () => { localStorage.theme = r.value; applyTheme(); };
});
document.querySelectorAll('[name=notify]').forEach(r => { r.onchange = () => send('/api/settings', {notify: r.value === 'on'}); });
$('settings').oninput = () => { $('settings').dirty = true; set('saved', ''); };
$('settings').onsubmit = async e => {
  e.preventDefault();
  const saved = await send('/api/settings', {name: $('set-name').value, goal: +$('set-goal').value});
  if (saved) $('settings').dirty = false;
  set('saved', saved ? 'Saved' : 'Couldn’t save. Is the server running?');
};
$('add').onclick = () => { $('drink-time').value = new Date().toTimeString().slice(0, 5); set('drink-error', ''); $('dialog').showModal(); $('drink-ml').select(); };
$('cancel').onclick = () => $('dialog').close();
document.querySelectorAll('.amounts button').forEach(b => b.onclick = () => { $('drink-ml').value = b.textContent; });
$('drink').onsubmit = async e => {
  e.preventDefault();
  const ts = new Date(`${day.date}T${$('drink-time').value}`).getTime() / 1000;
  if (ts > Date.now() / 1000) return set('drink-error', 'That time is in the future.');
  if (await send('/api/drinks', {ml: +$('drink-ml').value, ts})) $('dialog').close();
  else set('drink-error', 'Couldn’t save it. Is the server running?');
};
(async function loop() {
  await refresh();
  // The goal used to live in the browser; hand it to the server once.
  if (state && !state.diary.goal_set && +localStorage.goal) { const goal = +localStorage.goal; localStorage.removeItem('goal'); await send('/api/settings', {goal}); }
  setTimeout(loop, document.hidden ? 5000 : state?.linked && ['home', 'bottle'].includes(page()) ? 400 : 2000);
})();
