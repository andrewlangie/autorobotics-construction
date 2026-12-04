// Closed-loop check-in panel ("Closed-Loop Feedback in CHAP" guide, steps 5-8).
// Polls GET /api/checkin every 5 s. When the backend opens a question after a High
// prediction, shows a "Quick check" card (and speaks the first question once). The worker
// can also report at any time with "How do you feel? Tell CHAP". Answers are POSTed to
// /api/checkin/answer and saved by backend/checkin.py to live_output/<worker>/checkins.csv.
// Plain JavaScript, no build step.

const POLL_MS = 5000;
const MUTED = '#9ca3af';
const root = document.getElementById('checkin-panel');

const css = `
#checkin-panel { padding: 16px; margin-bottom: 16px; }
#checkin-panel .ci-head { display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap; margin-bottom:12px; }
#checkin-panel h3 { margin:0; }
#checkin-panel .ci-note { font-size:12px; color:${MUTED}; }
#checkin-panel .ci-grid { display:grid; grid-template-columns: 1fr 1fr; gap:16px; }
#checkin-panel .ci-card { background: rgba(255,255,255,0.03); border:1px solid rgba(148,163,184,0.12); border-radius:14px; padding:14px; }
#checkin-panel .ci-card.ask { border-color: rgba(56,189,248,0.6); background: rgba(56,189,248,0.07); }
#checkin-panel .ci-title { font-weight:700; font-size:15px; margin-bottom:4px; }
#checkin-panel .ci-q { margin:12px 0 6px; font-size:14px; }
#checkin-panel .ci-opts { display:flex; gap:8px; flex-wrap:wrap; }
#checkin-panel button { background: rgba(255,255,255,0.05); color:#e5e7eb; border:1px solid #334155; border-radius:10px; padding:8px 14px; font-size:14px; cursor:pointer; }
#checkin-panel button:hover { border-color:#38bdf8; }
#checkin-panel button.on { background:#0c4a6e; border-color:#38bdf8; color:#fff; }
#checkin-panel button.primary { background:#0369a1; border-color:#38bdf8; font-weight:600; margin-top:12px; }
#checkin-panel button:disabled { opacity:0.5; cursor:not-allowed; }
#checkin-panel input[type=text] { width:100%; background:#0b1220; color:#e5e7eb; border:1px solid #334155; border-radius:10px; padding:8px 10px; font-size:14px; }
#checkin-panel table { width:100%; border-collapse:collapse; font-size:12px; margin-top:6px; }
#checkin-panel th, #checkin-panel td { border-bottom:1px solid rgba(148,163,184,0.12); padding:4px 6px; text-align:left; }
#checkin-panel th { color:${MUTED}; font-weight:600; }
#checkin-panel td.num, #checkin-panel th.num { text-align:right; font-variant-numeric: tabular-nums; }
#checkin-panel .ci-msg { font-size:13px; margin-top:8px; min-height:18px; }
#checkin-panel .ci-empty { color:${MUTED}; font-size:13px; }
#checkin-panel .ci-section { font-size:12px; color:${MUTED}; margin:14px 0 2px; text-transform:uppercase; letter-spacing:0.04em; }
@media (max-width: 1200px) { #checkin-panel .ci-grid { grid-template-columns: 1fr; } }
`;

const LEVELS = ['low', 'medium', 'high', 'very_high'];
const ANSWERS = [['yes', 'Yes'], ['a_little', 'A little'], ['no', 'No']];
const pretty = s => (s ? s.replace(/_/g, ' ').replace(/^\w/, c => c.toUpperCase()) : '');
const clock = iso => (iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '–');
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

let state = null;
let form = null;          // { mode: 'prompt'|'self', id, answers: {}, what }
let spokenId = null;

function build() {
  root.classList.add('panel');
  const style = document.createElement('style'); style.textContent = css; document.head.appendChild(style);
  root.innerHTML = `
    <div class="ci-head">
      <div>
        <h3>Closed-loop check-ins</h3>
        <div class="ci-note">After a High prediction CHAP asks the worker whether it was right, and saves the answer
          as a new label (<code>live_output/&lt;worker&gt;/checkins.csv</code>).</div>
      </div>
      <button id="ci-self">How do you feel? Tell CHAP</button>
    </div>
    <div class="ci-grid">
      <div>
        <div id="ci-form"></div>
        <div class="ci-msg" id="ci-msg" role="status"></div>
      </div>
      <div class="ci-card">
        <div class="ci-title">Agreement</div>
        <div id="ci-agree"></div>
        <div class="ci-section">Predictions by level</div>
        <div id="ci-counts"></div>
      </div>
    </div>
    <div class="ci-section">Check-ins</div>
    <div id="ci-recent"></div>
  `;
  root.querySelector('#ci-self').addEventListener('click', () => {
    form = { mode: 'self', id: null, answers: {}, what: '' };
    renderForm();
  });
}

function questionsFor(f) {
  if (f.mode === 'self') return state.self_report_questions;
  return state.open ? state.open.questions : {};
}

function renderForm() {
  const box = root.querySelector('#ci-form');
  if (!state) { box.innerHTML = ''; return; }
  // keep the form in sync with the open question
  if (form && form.mode === 'prompt' && (!state.open || state.open.id !== form.id)) form = null;
  if (!form && state.open) form = { mode: 'prompt', id: state.open.id, answers: {}, what: state.open.predicted_cause || '' };
  if (!form) {
    box.innerHTML = `<div class="ci-card"><div class="ci-title">No question open</div>
      <div class="ci-empty">CHAP asks after a High prediction (at most once every ${state.settings.min_gap_min} min,
      only about the last ${state.settings.max_age_min} min). You can report how you feel at any time.</div></div>`;
    return;
  }
  const qs = questionsFor(form);
  const o = state.open;
  const header = form.mode === 'prompt'
    ? `<div class="ci-title">Quick check</div>
       <div class="ci-note">About ${clock(o.moment_time)} · ${esc(o.source_label)} predicted <b>${esc(pretty(o.predicted_level))}</b>
       · closes in ${Math.ceil(o.expires_in_s / 60)} min</div>`
    : `<div class="ci-title">How do you feel right now?</div><div class="ci-note">Self-report · answer any of the questions</div>`;
  let html = `<div class="ci-card ${form.mode === 'prompt' ? 'ask' : ''}">${header}`;
  for (const key of ['stressed', 'mind', 'tired']) {
    if (!qs[key]) continue;
    html += `<div class="ci-q">${esc(qs[key])}</div><div class="ci-opts">` +
      ANSWERS.map(([v, label]) => `<button data-q="${key}" data-v="${v}" class="${form.answers[key] === v ? 'on' : ''}"
        aria-pressed="${form.answers[key] === v}">${label}</button>`).join('') + '</div>';
  }
  html += `<div class="ci-q">${esc(qs.what)}</div><input type="text" id="ci-what" value="${esc(form.what)}" placeholder="e.g. waiting for materials">`;
  const ready = Object.keys(form.answers).length > 0;
  html += `<button class="primary" id="ci-send" ${ready ? '' : 'disabled'}>Send answer</button>`;
  if (form.mode === 'self') html += ` <button id="ci-cancel">Cancel</button>`;
  html += '</div>';
  box.innerHTML = html;

  box.querySelectorAll('button[data-q]').forEach(b => b.addEventListener('click', () => {
    form.answers[b.dataset.q] = b.dataset.v;
    form.what = box.querySelector('#ci-what').value;
    renderForm();
  }));
  box.querySelector('#ci-what').addEventListener('input', e => { form.what = e.target.value; });
  box.querySelector('#ci-send').addEventListener('click', send);
  const cancel = box.querySelector('#ci-cancel');
  if (cancel) cancel.addEventListener('click', () => { form = null; renderForm(); });
}

async function send() {
  const msg = root.querySelector('#ci-msg');
  const body = { id: form.id, what: form.what, ...form.answers };
  if (form.mode === 'self') body.worker = (state.open && state.open.worker) || lastWorker() || 'LIVE';
  try {
    const r = await fetch('./api/checkin/answer', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || r.statusText);
    msg.textContent = 'Answer saved. Thank you.';
    form = null;
    await poll();
  } catch (e) {
    msg.textContent = `Could not save: ${e.message}`;
  }
}

function lastWorker() {
  const r = state && state.recent.find(x => x.worker);
  return r ? r.worker : null;
}

function speak(text) {
  try {
    if (!('speechSynthesis' in window)) return;
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 0.95;
    window.speechSynthesis.speak(u);
  } catch (_) { /* speaking is optional */ }
}

function renderStats() {
  const labels = state.source_labels;
  const agree = Object.entries(state.agreement);
  root.querySelector('#ci-agree').innerHTML = agree.length
    ? `<table><tr><th>Source</th><th class="num">Asked</th><th class="num">Answered</th><th class="num">No answer</th><th class="num">High confirmed</th></tr>` +
      agree.map(([s, a]) => `<tr><td>${esc(labels[s] || s)}</td><td class="num">${a.asked}</td><td class="num">${a.answered}</td>
        <td class="num">${a.no_answer}</td><td class="num">${a.answered ? `${a.confirmed}/${a.answered} (${Math.round(100 * a.confirmed / a.answered)}%)` : '–'}</td></tr>`).join('') +
      '</table>'
    : '<div class="ci-empty">No questions asked yet.</div>';

  const counts = Object.entries(state.counts);
  root.querySelector('#ci-counts').innerHTML = counts.length
    ? `<table><tr><th>Source</th>${LEVELS.map(l => `<th class="num">${pretty(l)}</th>`).join('')}</tr>` +
      counts.map(([s, c]) => `<tr><td>${esc(labels[s] || s)}</td>${LEVELS.map(l => `<td class="num">${c[l] || 0}</td>`).join('')}</tr>`).join('') +
      '</table>'
    : '<div class="ci-empty">No predictions yet.</div>';

  const recent = state.recent;
  root.querySelector('#ci-recent').innerHTML = recent.length
    ? `<table><tr><th>Moment</th><th>Worker</th><th>Source</th><th>Predicted</th><th>Stressed</th><th>Mind working hard</th>
        <th>Tired</th><th>What was going on</th><th>Agreed</th></tr>` +
      recent.map(r => `<tr><td>${clock(r.moment_time)}</td><td>${esc(r.worker)}</td><td>${esc(labels[r.source] || r.source)}</td>
        <td>${esc(pretty(r.predicted_level)) || '–'}</td>
        <td>${r.status === 'no answer' ? '<i>no answer</i>' : esc(r.felt_stressed) || '–'}</td><td>${esc(r.mind_working_hard) || '–'}</td>
        <td>${esc(r.felt_tired) || '–'}</td><td>${esc(r.what_was_going_on) || '–'}</td><td>${esc(pretty(r.agreed)) || '–'}</td></tr>`).join('') +
      '</table>'
    : '<div class="ci-empty">No check-ins yet.</div>';
}

async function poll() {
  try {
    const r = await fetch(`./api/checkin?t=${Date.now()}`, { cache: 'no-store' });
    if (!r.ok) throw new Error(r.statusText);
    state = await r.json();
  } catch (_) {
    root.querySelector('#ci-form').innerHTML = '<div class="ci-empty">Check-ins unavailable (restart backend/serve_dashboard.py).</div>';
    return;
  }
  if (state.open && state.open.id !== spokenId) {
    spokenId = state.open.id;
    speak(`Quick check. ${state.open.questions.stressed}`);
  }
  // don't rebuild the form while the worker is typing in it
  const typing = document.activeElement && document.activeElement.id === 'ci-what';
  if (!typing) renderForm();
  renderStats();
}

if (root) {
  build();
  poll();
  setInterval(poll, POLL_MS);
}
