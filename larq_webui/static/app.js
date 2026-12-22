const $ = id => document.getElementById(id);
const set = (id, text) => { $(id).textContent = text; };
const num = n => Math.round(n).toLocaleString();
const clock = s => new Date(s * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
const secs = s => `${String(Math.floor(s / 3600) % 24).padStart(2, '0')}:${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}`;
const when = s => new Date(s * 1000).toLocaleString([], {weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'});
let state, drawn;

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

function tip(text, x, y) {
  const t = $('tip');
  t.hidden = !text;
  if (!text) return;
  t.textContent = text;
  t.style.left = Math.min(Math.max(4, x - t.offsetWidth / 2), innerWidth - t.offsetWidth - 4) + 'px';
  t.style.top = Math.max(4, y - t.offsetHeight - 12) + 'px';
}

function frame(id, max, step) {
  const box = $(id), W = box.clientWidth, H = box.clientHeight;
  box.replaceChildren();
  const svg = el(box, 'svg', {viewBox: `0 0 ${W} ${H}`, role: 'group'});
  const f = {svg, W, H, L: 44, R: W - 12, T: 18, B: H - 24};
  f.y = v => f.B - (f.B - f.T) * v / max;
  for (let v = 0; v <= max; v += step) {
    el(svg, 'line', {x1: f.L, x2: f.R, y1: f.y(v), y2: f.y(v), class: 'grid'});
    el(svg, 'text', {x: f.L - 8, y: f.y(v) + 4, 'text-anchor': 'end'}, num(v));
  }
  return f;
}

function drawWeek(goal) {
  const days = state.daily, top = Math.max(goal, ...days.map(d => d.ml));
  const step = top > 3000 ? 1000 : top > 1200 ? 500 : 250, max = Math.ceil(top * 1.05 / step) * step;
  const f = frame('week', max, step), band = (f.R - f.L) / days.length, w = Math.min(24, band * .6);
  days.forEach((d, i) => {
    const name = i === days.length - 1 ? 'Today' : new Date(d.day + 'T12:00').toLocaleDateString([], {weekday: 'short'});
    const cx = f.L + band * (i + .5), y = f.y(d.ml), h = f.B - y, r = Math.min(4, h), label = `${num(d.ml)} ml, ${name}`;
    const g = el(f.svg, 'g', {tabindex: 0, role: 'img', 'aria-label': label});
    el(g, 'rect', {x: cx - band / 2, y: f.T, width: band, height: f.B - f.T, fill: 'transparent'});
    if (h > 0) el(g, 'path', {class: 'bar', d: `M${cx - w / 2} ${f.B}V${y + r}q0-${r} ${r}-${r}h${w - 2 * r}q${r} 0 ${r} ${r}V${f.B}z`});
    el(g, 'text', {x: cx, y: y - 6, 'text-anchor': 'middle', class: 'v'}, num(d.ml));
    el(f.svg, 'text', {x: cx, y: f.H - 6, 'text-anchor': 'middle'}, name);
    const show = () => { const b = g.getBoundingClientRect(); tip(label, b.x + b.width / 2, b.y + y - f.T); };
    g.onpointerenter = g.onfocus = show;
    g.onpointerleave = g.onblur = () => tip();
  });
  el(f.svg, 'line', {x1: f.L, x2: f.R, y1: f.y(goal), y2: f.y(goal), class: 'goal'});
  el(f.svg, 'text', {x: f.R, y: f.y(goal) - 5, 'text-anchor': 'end'}, `Goal ${num(goal)}`);
}

function drawHistory() {
  const pts = state.history;
  if (!pts.length) { $('history').textContent = 'No readings in the last 48 hours.'; return; }
  const step = state.size > 800 ? 250 : 200, f = frame('history', Math.ceil(state.size / step) * step, step);
  const end = state.now, start = end - 48 * 3600, x = t => f.L + (f.R - f.L) * (t - start) / (end - start);
  const tick = new Date(start * 1000);
  tick.setMinutes(0, 0, 0);
  for (tick.setHours(Math.ceil((tick.getHours() + 1) / 12) * 12); tick / 1000 < end; tick.setHours(tick.getHours() + 12)) {
    const px = x(tick / 1000), midnight = tick.getHours() === 0;
    if (px > f.L + 16 && px < f.R - 16)
      el(f.svg, 'text', {x: px, y: f.H - 6, 'text-anchor': 'middle'}, midnight ? tick.toLocaleDateString([], {weekday: 'short'}) : clock(tick / 1000));
  }
  // The level holds between readings, so step rather than slope.
  let d = `M${x(pts[0].ts)} ${f.y(pts[0].ml)}`;
  for (const p of pts.slice(1)) d += `H${x(p.ts)}V${f.y(p.ml)}`;
  d += `H${f.R}`;
  el(f.svg, 'path', {class: 'wash', d: `${d}V${f.B}H${x(pts[0].ts)}z`});
  el(f.svg, 'path', {class: 'lvl', d});
  const hair = el(f.svg, 'line', {y1: f.T, y2: f.B, class: 'grid', visibility: 'hidden'});
  const dot = el(f.svg, 'circle', {r: 5, class: 'dot'});
  const last = pts.length - 1;
  let at = last;
  const place = i => { at = i; dot.setAttribute('cx', x(pts[i].ts)); dot.setAttribute('cy', f.y(pts[i].ml)); };
  const show = i => {
    place(i);
    hair.setAttribute('x1', x(pts[i].ts)); hair.setAttribute('x2', x(pts[i].ts)); hair.setAttribute('visibility', 'visible');
    const b = f.svg.getBoundingClientRect();
    tip(`${num(pts[i].ml)} ml, ${when(pts[i].ts)}`, b.x + x(pts[i].ts), b.y + f.y(pts[i].ml));
  };
  const hide = () => { place(last); hair.setAttribute('visibility', 'hidden'); tip(); };
  place(last);
  f.svg.setAttribute('tabindex', 0);
  f.svg.setAttribute('aria-label', 'Water level over the last 48 hours. Use the arrow keys to step through readings.');
  f.svg.onpointermove = e => {
    const px = e.clientX - f.svg.getBoundingClientRect().x;
    show(pts.reduce((best, p, i) => Math.abs(x(p.ts) - px) < Math.abs(x(pts[best].ts) - px) ? i : best, 0));
  };
  f.svg.onpointerleave = f.svg.onblur = hide;
  f.svg.onfocus = () => show(at);
  f.svg.onkeydown = e => {
    const move = {ArrowLeft: -1, ArrowRight: 1}[e.key];
    if (move) { e.preventDefault(); show(Math.min(last, Math.max(0, at + move))); }
  };
}

const STATES = {on: 'Awake', idle: 'Idle', charging: 'Charging', charged: 'Fully charged', hydration_reminder: 'Reminding you',
  battery_low: 'Low on battery', measuring: 'Measuring', locked: 'Locked', fault: 'Reporting a fault',
  uv_maintenance: 'Cleaning', uv_normal: 'Cleaning', uv_adventure: 'Cleaning', uv_interlock: 'UV blocked'};

async function choose(bottle) {
  await fetch('/api/choose', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({bottle})}).catch(() => {});
  refresh();
}

function renderPicker() {
  set('status', state.found.length ? 'Scanning for bottles…' : 'Looking for bottles nearby…');
  const key = JSON.stringify(state.found);
  if (key === drawn) return;
  drawn = key;
  $('found').replaceChildren(...state.found.map(b => {
    const li = document.createElement('li'), name = document.createElement('span'), button = document.createElement('button');
    name.textContent = `${b.name} (signal ${b.signal} dBm)`;
    button.textContent = 'This is mine';
    button.onclick = () => choose(b.name);
    li.append(name, button);
    return li;
  }));
}

function render() {
  const picking = !state.bottle;
  $('picker').hidden = !picking;
  document.querySelector('main').hidden = $('measure').hidden = $('change').hidden = picking;
  if (picking) { $('notice').hidden = true; tip(); renderPicker(); return; }
  const s = state, i = s.info, goal = +localStorage.goal || 2000, busy = s.status === 'searching' || s.status === 'syncing';
  const seen = s.synced_at ? `Synced ${ago(s.synced_at)}` : 'Not synced yet';
  $('change').title = `Connected to ${s.bottle}`;
  set('status', {starting: 'Starting…', searching: `Looking for the bottle… ${seen}`, syncing: `Reading the bottle… ${seen}`,
    ok: seen, not_found: `Bottle not found. ${seen}`, error: `Connection failed. ${seen}`}[s.status]);
  if (s.following) set('status', s.linked ? `● Connected live. ${seen}` : `○ Not connected, retrying… ${seen}`);
  $('measure').disabled = busy || s.measuring;
  set('measure', s.measuring || busy ? 'Working…' : 'Measure now');

  const notes = [];
  if (s.status === 'not_found') notes.push('The bottle may be asleep, out of range or connected to your phone. Pick it up or tap it; the app keeps retrying.');
  if (s.status === 'error') notes.push(`Bluetooth error: ${s.error}. Retrying shortly.`);
  if (Math.abs(i.clock_offset || 0) > 300) notes.push('The bottle’s clock is wrong, so drink times may be off. Opening the LARQ phone app resets it.');
  if (s.sensor_busy) notes.push(s.measuring ? 'The bottle can’t measure right now, because it’s running a UV clean or something is covering the sensor under the cap. Trying again shortly; the level shown is the earlier one.'
    : 'The bottle refused to measure, so the level shown is the earlier one. Wipe the sensor under the cap, stand the bottle upright and try again.');
  set('notice', notes.join(' '));
  $('notice').hidden = !notes.length;

  const l = s.level, pct = l?.ml == null ? 0 : l.ml / s.size;
  set('level', !l ? '–' : l.ml == null ? 'Can’t tell' : `${num(l.ml)} ml`);
  set('level-sub', !l ? '' : l.blocked ? `Something was covering the sensor under the cap ${ago(l.ts)}. Wipe it dry and measure again.` : l.ml == null ? `No water surface found ${ago(l.ts)}. It may be empty or tilted.` : `${Math.round(pct * 100)}% of ${s.size} ml, measured ${ago(l.ts)}`);
  // Live tilt: tip the bottle, keep the water surface level around the body's centre.
  const m = s.motion, tilting = s.linked && m && m.angle != null && s.now - m.seen < 12;
  const lean = tilting && m.angle > 5 ? m.angle * (m.x < 0 ? -1 : 1) : 0, rad = lean * Math.PI / 180;
  const squash = Math.min(1, Math.abs(Math.cos(rad)) + .45 * Math.abs(Math.sin(rad)));
  $('bottle').style.transform = `rotate(${lean}deg) scale(${1 - .45 * Math.abs(Math.sin(rad))})`;
  $('slosh').style.transform = `rotate(${-lean}deg)`;
  $('water').style.y = `${198 + (122 - 244 * pct) * squash}px`;
  const pose = !tilting ? null : m.angle < 15 ? 'Upright' : m.angle < 60 ? 'Tilted' : m.angle < 120 ? 'Lying on its side' : 'Upside down';
  set('tilt', pose ? pose + (m.moving ? ', moving' : '') : 'Not known yet');
  set('tilt-sub', !tilting ? (s.following ? '' : 'Go live to follow it.') : `${m.angle}° from upright.${m.angle >= 15 ? ' Stand it upright before measuring, or the water level will be off.' : ''}`);

  const today = s.daily.at(-1).ml, progress = Math.min(100, Math.round(today / goal * 100));
  set('today', `${num(today)} ml`);
  $('goal-meter').firstElementChild.style.width = progress + '%';
  $('goal-meter').setAttribute('aria-valuenow', progress);

  if (i.battery != null) {
    set('battery', `${i.battery}%`);
    set('battery-sub', i.state === 'charging' ? 'Charging' : i.state === 'charged' ? 'Fully charged' : i.battery <= 20 ? '⚠ Low, not charging' : 'Not charging');
    set('state', STATES[i.state] || i.state.replaceAll('_', ' '));
    set('state-sub', s.linked ? 'Live' : s.synced_at ? `At last sync, ${clock(s.synced_at)}` : '');
    const r = i.reminder;
    set('reminder', r.state ? `Every ${Math.round(r.every / 60)} min` : 'Off');
    set('reminder-sub', r.state ? `${secs(r.start)} to ${secs(r.stop)}${r.state === 2 ? ', adaptive' : ''}` : '');
  }
  const uv = s.uv.filter(u => u.mode !== 'stop'), u = uv.at(-1);
  set('uv', u ? ago(u.ts) : '–');
  set('uv-sub', u ? `${u.mode[0].toUpperCase() + u.mode.slice(1)} cycle, ${uv.filter(v => v.ts > s.now - 86400).length} in 24 h` : 'None in 7 days');

  const c = s.cap, fresh = c && s.now - c.seen < 8 && (s.linked || !s.following);
  set('cap', !c || (s.following && !fresh) ? 'Not known yet' : c.closed ? '● Closed' : '○ Open');
  set('cap-sub', s.following ? (fresh ? `Live. Sensors: magnet ${c.closed ? 1 : 0}, bottle ${c.bottle.value}${c.bottle.on ? ' (on)' : ''}, sip ${c.sip.value}${c.sip.on ? ' (on)' : ''}` : 'Not connected. Looking for the bottle…')
    : c ? `Checked ${ago(c.seen)}. Go live to follow it in real time.` : 'Go live to follow it in real time.');
  set('live', s.following ? 'Stop live' : 'Go live');
  $('live').setAttribute('aria-pressed', s.following);
  $('cap-log').replaceChildren(...s.cap_log.slice(-6).reverse().map(e => {
    const li = document.createElement('li');
    li.textContent = `${new Date(e.ts * 1000).toLocaleTimeString()} ${e.closed ? 'Closed' : 'Opened'}`;
    return li;
  }));

  const job = s.purifier, active = job && (job.phase === 'waiting' || job.phase === 'running');
  const mode = {standard: 'Normal', adventure: 'Adventure', maintenance: 'Quick maintenance', stop: 'Stop'}[job?.mode];
  set('uv-now', !job ? 'Ready' : job.phase === 'waiting' ? `${mode}: looking for the bottle, up to 45 s…`
    : job.phase === 'running' ? `${mode} running, ${Math.floor(s.now - job.started)} s` : job.mode === 'stop' ? job.message : `${mode}: ${job.message}`);
  document.querySelectorAll('[data-uv]').forEach(b => { b.disabled = b.dataset.uv === 'stop' ? !!job?.stop && active : active; });

  // Redraw charts and table only when something changed, so hover and focus survive polling.
  const key = JSON.stringify([s.daily, s.history, s.events, s.size, goal, innerWidth]);
  if (key === drawn) return;
  drawn = key;
  tip();
  drawWeek(goal);
  drawHistory();
  $('events').replaceChildren(...s.events.toReversed().map(e => {
    const tr = document.createElement('tr');
    [when(e.ts), e.kind === 'drink' ? 'Drink' : 'Refill', `${e.kind === 'drink' ? '−' : '+'}${num(e.ml)} ml`].forEach((t, n) => {
      const td = tr.insertCell(); td.textContent = t; if (n === 2) td.className = 'n';
    });
    return tr;
  }));
}

async function refresh() {
  try {
    const r = await fetch('/api/state');
    if (!r.ok) throw new Error(r.status);
    state = await r.json();
  } catch {
    set('status', 'The larq-webui server is not running.');
    return;
  }
  render();
}

$('goal').value = +localStorage.goal || 2000;
$('goal').onchange = e => {
  localStorage.goal = Math.min(6000, Math.max(250, +e.target.value || 2000));
  e.target.value = localStorage.goal;
  if (state) render();
};
$('change').onclick = () => choose(null);
$('measure').onclick = async () => {
  $('measure').disabled = true;
  await fetch('/api/measure', {method: 'POST'}).catch(() => {});
  refresh();
};
addEventListener('resize', () => state && render());
document.querySelectorAll('[data-uv]').forEach(b => b.onclick = async () => {
  b.disabled = true;
  await fetch('/api/uv', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: b.dataset.uv})}).catch(() => {});
  refresh();
});
$('live').onclick = async () => {
  await fetch('/api/live', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({on: !state.following})}).catch(() => {});
  refresh();
};
(async function loop() {
  await refresh();
  setTimeout(loop, state?.following ? 300 : 2000);
})();
