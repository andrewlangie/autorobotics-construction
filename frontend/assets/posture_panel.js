/* Posture risk monitor tab.
 *
 * Talks to serve_dashboard.py:
 *   GET  /api/posture/results  -> model comparison + list of recordings
 *   GET  /api/posture/state    -> latest readings, predictions, feedback events
 *   POST /api/posture/start    -> {source:"replay", participant, condition, speed, held_out} or {source:"manual"}
 *   POST /api/posture/stop
 *   POST /api/posture/manual   -> {angle}
 *   POST /api/posture/start    -> {source:"polar", worker_id, with_exo}   (live Polar H10)
 *   POST /api/posture/reading  -> {source:"polar", readings:[{t, pitch}, ...]}
 * The Polar H10 Bluetooth code lives in assets/polar_h10.js.
 */
(function () {
  const POLL_MS = 400;
  const CHART_SECONDS = 30;
  const LEVEL_CLASS = ['low', 'medium', 'high'];
  const LEVEL_NAME = ['Low', 'Medium', 'High'];
  const LEVEL_COLOR = ['#22c55e', '#f59e0b', '#ef4444'];

  const view = document.getElementById('postureView');
  const psychView = document.getElementById('psychView');
  const tabs = document.querySelectorAll('.tab');

  let source = 'replay';
  let results = null;
  let lastState = null;
  let pollTimer = null;
  let seenEvents = null;      // keys of feedback events already announced
  let lastSession = null;
  let bannerUntil = 0;

  // ---------------------------------------------------------------- layout
  view.innerHTML = `
    <div class="panel pv-card pv-intro">
      <b>What this does:</b> reads the worker's forward-bending angle (pitch from the sensor, 10 readings/second).
      Every second it looks at the last 2 seconds and forecasts the posture risk for the <b>next 2 seconds</b>:
      <b>Low</b> (stays &le;20&deg;), <b>Medium</b> (goes past 20&deg;), or <b>High</b> (goes past 45&deg;).
      Feedback is only given after <b>3 High forecasts in a row</b>. Low/Medium never triggers feedback.
    </div>

    <div class="panel pv-card">
      <div class="pv-controls">
        <div class="grp">
          <label>Input source</label>
          <div class="pv-seg" id="pvSource">
            <button data-src="polar">Live Polar H10</button>
            <button data-src="replay" class="on">Replay recorded worker</button>
            <button data-src="manual">Manual simulator</button>
          </div>
        </div>
        <div class="grp" id="pvReplayOpts1">
          <label for="pvRecording">Recording</label>
          <select id="pvRecording"></select>
        </div>
        <div class="grp" id="pvReplayOpts2" style="min-width:90px">
          <label for="pvSpeed">Speed</label>
          <select id="pvSpeed"><option value="1">1x (real time)</option><option value="2">2x</option><option value="4">4x</option></select>
        </div>
        <div class="grp" id="pvReplayOpts3">
          <label class="check"><input type="checkbox" id="pvHeldOut" checked /> Model has never seen this worker</label>
          <label class="check"><input type="checkbox" id="pvVoice" checked /> Speak feedback out loud</label>
        </div>
        <div class="grp" style="min-width:auto">
          <div style="display:flex; gap:8px">
            <button class="pv-btn" id="pvStart">Start</button>
            <button class="pv-btn stop" id="pvStop">Stop</button>
          </div>
        </div>
        <div class="grp">
          <div class="pv-status" id="pvStatus">Loading...</div>
          <div class="pv-progress"><span id="pvProgress"></span></div>
        </div>
      </div>
    </div>

    <div class="panel pv-card pv-manual" id="pvManual" hidden>
      <div class="pv-slider-wrap">
        <label for="pvAngle">Bending angle you are simulating: <b id="pvAngleVal">5&deg;</b></label>
        <input type="range" id="pvAngle" min="-10" max="90" step="1" value="5" />
        <div class="pv-ticks"><span>-10&deg;</span><span>20&deg; (bad starts)</span><span>45&deg; (critical starts)</span><span>90&deg;</span></div>
      </div>
      <div class="pv-presets">
        <button class="pv-btn small" data-angle="5">Stand upright (5&deg;)</button>
        <button class="pv-btn small" data-angle="32">Moderate bend (32&deg;)</button>
        <button class="pv-btn small" data-angle="65">Deep bend (65&deg;)</button>
      </div>
    </div>

    <div class="panel pv-card pv-polar" id="pvPolar" hidden>
      <div class="pv-polar-row">
        <button class="pv-btn" id="pvPolarConnect">Connect Polar H10</button>
        <button class="pv-btn stop" id="pvPolarDisconnect" disabled>Disconnect</button>
        <div class="pv-polar-status" id="pvPolarStatus">Not connected. Put the sensor on, then click Connect, then click Start.</div>
      </div>
      <div class="pv-polar-grid">
        <div>
          <div class="pv-lbl">How to turn the sensor into an angle</div>
          <div class="pv-seg" id="pvAngleMethod">
            <button data-m="calibrated" class="on">Calibrated to the wearer (recommended)</button>
            <button data-m="dbr">DBR Posture formula</button>
          </div>
          <div class="small" id="pvMethodHelp" style="margin-top:6px"></div>
        </div>
        <div class="pv-calib" id="pvCalib">
          <div class="pv-calib-step"><span class="n" id="pvCal1n">1</span><span>Stand up straight and still, then click</span>
            <button class="pv-btn small" id="pvCalUp" disabled>I'm standing upright</button></div>
          <div class="pv-calib-step"><span class="n" id="pvCal2n">2</span><span>Bend forward about 45&deg; and hold, then click</span>
            <button class="pv-btn small" id="pvCalFwd" disabled>I'm bending forward</button></div>
          <div class="small" id="pvCalMsg"></div>
        </div>
        <div>
          <div class="pv-lbl">Sensor angle right now</div>
          <div class="pv-polar-angle" id="pvPolarAngle">--</div>
          <label class="check"><input type="checkbox" id="pvPolarExo" /> Wearer has an exoskeleton on</label>
        </div>
      </div>
    </div>

    <div class="pv-tiles">
      <div class="panel pv-tile"><div class="k">Current angle (live reading)</div><div class="v" id="pvAngleNow">--</div><div class="s" id="pvPostureNow">waiting for data</div></div>
      <div class="panel pv-tile"><div class="k">Forecast: risk in the next 2 seconds</div><div class="v"><span class="pv-level none" id="pvForecast">--</span></div>
        <div class="pv-probs" id="pvProbs"></div></div>
      <div class="panel pv-tile"><div class="k">High forecasts in a row (feedback at 3)</div>
        <div class="pv-dots" id="pvDots"><div class="pv-dot">1</div><div class="pv-dot">2</div><div class="pv-dot">3</div></div>
        <div class="s" id="pvStreakText">Resets to 0 on any Low or Medium forecast.</div></div>
      <div class="panel pv-tile"><div class="k">Feedback given this session</div><div class="v" id="pvAlertCount">0</div><div class="s" id="pvCounts">Low 0 &middot; Medium 0 &middot; High 0 forecasts</div></div>
    </div>

    <div class="pv-main">
      <div class="panel pv-card">
        <div class="detail-head"><h3>Bending angle & forecasts (the last ${CHART_SECONDS}s)</h3><div class="small" id="pvWorker"></div></div>
        <div class="pv-chart-wrap"><canvas id="pvChart"></canvas><div class="pv-tooltip" id="pvTip"></div></div>
        <div class="pv-legend">
          <span><i style="background:#38bdf8"></i>Angle (degrees)</span>
          <span><i style="background:${LEVEL_COLOR[0]}"></i>Low forecast</span>
          <span><i style="background:${LEVEL_COLOR[1]}"></i>Medium forecast</span>
          <span><i style="background:${LEVEL_COLOR[2]}"></i>High forecast</span>
          <span><i style="background:#fff"></i>Feedback given</span>
        </div>
      </div>
      <div class="panel pv-card">
        <h3>Worker feedback</h3>
        <div class="pv-banner" id="pvBanner">No feedback yet. The worker only hears something after 3 High forecasts in a row.</div>
        <div class="small" style="margin-top:12px">Feedback log (also saved to posture_feedback_log.csv)</div>
        <div class="pv-log" id="pvLog"></div>
      </div>
    </div>

    <div class="grid-2">
      <div class="panel pv-card">
        <h3>How the prediction works</h3>
        <div class="pv-pipeline">
          <div class="pv-step"><div class="n">1</div><div class="d"><b>Sensor</b> - sensor pitch angle, 10 readings per second.</div></div>
          <div class="pv-step"><div class="n">2</div><div class="d"><b>Window</b> - every second, take the last 2 seconds (20 readings).</div></div>
          <div class="pv-step"><div class="n">3</div><div class="d"><b>Features</b> - 15 summary numbers: mean, median, min, max, spread, slope, movement speed, % of time past 20&deg;/45&deg;, exoskeleton on/off...</div></div>
          <div class="pv-step"><div class="n">4</div><div class="d"><b>Model</b> - <span id="pvModelName">...</span> forecasts Low / Medium / High for the next 2 seconds.</div></div>
          <div class="pv-step"><div class="n">5</div><div class="d"><b>Feedback rule</b> - Low or Medium: stay quiet and reset the count. High: count + 1. At 3 in a row: say <i>"Unsafe posture detected. Stand upright and reposition."</i></div></div>
        </div>
      </div>
      <div class="panel pv-card">
        <h3>Algorithms compared (tested on people the model never saw)</h3>
        <div id="pvTable" class="small">Loading...</div>
      </div>
    </div>
  `;

  const $ = id => document.getElementById(id);

  // ---------------------------------------------------------------- tabs
  function showView(name) {
    const posture = name === 'posture';
    psychView.hidden = posture;
    view.hidden = !posture;
    tabs.forEach(t => t.classList.toggle('active', t.dataset.view === name));
    if (posture) { startPolling(); requestAnimationFrame(() => lastState && drawChart(lastState)); }
    else stopPolling();
  }
  tabs.forEach(t => t.addEventListener('click', () => { location.hash = t.dataset.view === 'posture' ? 'posture' : ''; showView(t.dataset.view); }));

  // ---------------------------------------------------------------- api
  async function api(path, body) {
    const opts = body === undefined ? { cache: 'no-store' } : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    };
    const res = await fetch(path, opts);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  async function loadResults() {
    try {
      results = await api('/api/posture/results');
    } catch (e) {
      $('pvStatus').textContent = `Could not load the posture model: ${e.message}`;
      return;
    }
    $('pvModelName').textContent = results.selected_model;
    const sel = $('pvRecording');
    sel.innerHTML = '';
    results.recordings.forEach(r => {
      const o = document.createElement('option');
      o.value = `${r.participant}|${r.condition}`;
      o.textContent = `Participant ${r.participant} - ${r.condition} exoskeleton (${Math.round(r.seconds)} s, ${r.pct_over_45}% critical)`;
      sel.appendChild(o);
    });
    sel.value = '3|with';
    renderTable();
  }

  function renderTable() {
    const rows = results.models.map(m => {
      const cls = m.model === results.selected_model ? 'best' : (m.model.startsWith('Baseline') ? 'base' : '');
      return `<tr class="${cls}"><td>${m.model}${cls === 'best' ? ' (selected)' : ''}</td><td>${m.balanced_accuracy.toFixed(2)}</td>
        <td>${m.macro_f1.toFixed(2)}</td><td>${m.high_recall.toFixed(2)}</td><td>${m.episodes}</td><td>${m.false_alarms}</td></tr>`;
    }).join('');
    $('pvTable').innerHTML = `<table class="pv-table"><thead><tr><th>Model</th><th>Balanced acc.</th><th>Macro F1</th>
      <th>High caught</th><th>Episodes caught</th><th>False alarms</th></tr></thead><tbody>${rows}</tbody></table>
      <div class="small" style="margin-top:8px">Leave-one-participant-out test on ${results.n_windows} windows. 1.00 = perfect.
      "Episodes caught" = sustained High periods where feedback fired in time. Full details: posture/results/RESULTS.md</div>`;
  }

  // ---------------------------------------------------------------- controls
  function setSource(src) {
    source = src;
    document.querySelectorAll('#pvSource button').forEach(x => x.classList.toggle('on', x.dataset.src === src));
    ['pvReplayOpts1', 'pvReplayOpts2'].forEach(id => { $(id).hidden = src !== 'replay'; });
    $('pvHeldOut').parentElement.hidden = src !== 'replay';
    $('pvManual').hidden = src !== 'manual';
    $('pvPolar').hidden = src !== 'polar';
  }
  $('pvSource').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (b) setSource(b.dataset.src);
  });
  let syncedSource = false;   // on page load, show whatever the server is already running

  $('pvStart').addEventListener('click', async () => {
    primeVoice();
    try {
      if (source === 'manual') {
        await api('/api/posture/start', { source: 'manual', angle: Number($('pvAngle').value) });
      } else if (source === 'polar') {
        await startPolarSession();
      } else {
        const [participant, condition] = $('pvRecording').value.split('|');
        await api('/api/posture/start', {
          source: 'replay', participant: Number(participant), condition,
          speed: Number($('pvSpeed').value), held_out: $('pvHeldOut').checked,
        });
      }
    } catch (e) { $('pvStatus').textContent = `Error: ${e.message}`; }
  });
  $('pvStop').addEventListener('click', () => { stopPolarStreaming(); api('/api/posture/stop', {}).catch(() => {}); });

  let angleTimer = null;
  function sendAngle(v) {
    $('pvAngle').value = v;
    $('pvAngleVal').innerHTML = `${v}&deg;`;
    clearTimeout(angleTimer);
    angleTimer = setTimeout(() => api('/api/posture/manual', { angle: Number(v) }).catch(() => {}), 60);
  }
  $('pvAngle').addEventListener('input', e => sendAngle(e.target.value));
  document.querySelectorAll('#pvManual [data-angle]').forEach(b => b.addEventListener('click', () => sendAngle(b.dataset.angle)));

  // ---------------------------------------------------------------- live Polar H10
  const Kit = window.PolarH10Kit;
  const pl = {
    recent: [],                         // last 1 s of raw samples (for calibration + signal check)
    resampler: new Kit.Resampler(0.1),  // -> 10 readings per second, like the training data
    calib: new Kit.Calibration(),
    method: 'calibrated',
    streaming: false,                   // true while readings are being sent to the server
    queue: [],
    t0: null,
    connInfo: '',
    lastPreview: 0,
  };
  const polar = new Kit.PolarH10({
    onSamples: onPolarSamples,
    onStatus: t => setPolarStatus(t),
    onBattery: b => { pl.battery = b; },
    onDisconnect: () => {
      updatePolarButtons();
      setPolarStatus(pl.streaming
        ? 'Sensor disconnected (out of range or switched off). Click Connect - the session carries on when it is back.'
        : 'Sensor disconnected. Click Connect to reconnect.', true);
    },
  });

  function setPolarStatus(text, warn = false) {
    const el = $('pvPolarStatus');
    el.textContent = text;
    el.classList.toggle('warn', warn);
  }

  function updatePolarButtons() {
    const on = polar.connected;
    $('pvPolarConnect').textContent = on ? 'Connected' : (polar.device ? 'Reconnect' : 'Connect Polar H10');
    $('pvPolarConnect').disabled = on;
    $('pvPolarDisconnect').disabled = !on;
    $('pvCalUp').disabled = !on;
    $('pvCalFwd').disabled = !on || !pl.calib.up;
    $('pvCal1n').classList.toggle('done', Boolean(pl.calib.up));
    $('pvCal2n').classList.toggle('done', pl.calib.ready);
  }

  function setAngleMethod(m) {
    pl.method = m;
    document.querySelectorAll('#pvAngleMethod button').forEach(b => b.classList.toggle('on', b.dataset.m === m));
    $('pvCalib').hidden = m !== 'calibrated';
    $('pvMethodHelp').textContent = m === 'calibrated'
      ? 'Calibration takes a few seconds. 0° = how the wearer stands upright.'
      : 'Pitch = atan2(Ax, sqrt(Ay² + Az²))';
  }
  $('pvAngleMethod').addEventListener('click', e => { const b = e.target.closest('button'); if (b) setAngleMethod(b.dataset.m); });
  setAngleMethod('calibrated');
  updatePolarButtons();
  if (!Kit.PolarH10.supported()) {
    setPolarStatus('This browser cannot use Bluetooth. Open the dashboard in Google Chrome to use the Polar H10.', true);
    $('pvPolarConnect').disabled = true;
  }

  function polarAngle(v) {
    return pl.method === 'dbr' ? Kit.dbrPitch(v) : pl.calib.angle(v);
  }

  function onPolarSamples(samples) {
    samples.forEach(s => {
      pl.recent.push(s);
      pl.resampler.push(s.t, s.v).forEach(r => {
        const angle = polarAngle(r.v);
        if (angle === null) return;
        if (pl.streaming) {
          if (pl.t0 === null) pl.t0 = r.t;
          pl.queue.push({ t: Math.round((r.t - pl.t0) * 1000) / 1000, pitch: Math.round(angle * 100) / 100 });
        }
      });
    });
    const tEnd = pl.recent[pl.recent.length - 1].t;
    while (pl.recent.length && pl.recent[0].t < tEnd - 1.0) pl.recent.shift();

    if (Date.now() - pl.lastPreview < 150) return;   // repaint about 7 times a second
    pl.lastPreview = Date.now();
    const g = Math.hypot(...Kit.average(pl.recent.map(s => s.v))) / 1000;
    const ok = g > 0.7 && g < 1.3;
    const parts = [pl.connInfo, pl.battery != null ? `battery ${pl.battery}%` : '',
      ok ? `signal OK (gravity ${g.toFixed(2)} g)` : `signal looks wrong (${g.toFixed(2)} g instead of about 1 g)`,
      pl.streaming ? 'SENDING to the posture model' : 'press Start (above) to begin predictions'];
    setPolarStatus(parts.filter(Boolean).join(' · '), !ok);
    const a = polarAngle(Kit.average(pl.recent.map(s => s.v)));
    $('pvPolarAngle').innerHTML = a === null ? '<span class="small">finish calibration to see the angle</span>' : `${a.toFixed(1)}&deg;`;
  }

  $('pvPolarConnect').addEventListener('click', async () => {
    primeVoice();
    $('pvPolarConnect').disabled = true;
    try {
      await polar.connect();
      pl.connInfo = `${polar.name} · ${polar.sampleRate} Hz`;
      pl.resampler.reset();
      pl.recent = [];
    } catch (e) {
      const cancelled = e && e.name === 'NotFoundError';
      setPolarStatus(cancelled ? 'No sensor chosen. Make sure the sensor is worn (it sleeps when not touching skin) and try again.'
        : `Could not connect: ${e.message}`, true);
    }
    updatePolarButtons();
  });

  $('pvPolarDisconnect').addEventListener('click', async () => {
    if (pl.streaming) { stopPolarStreaming(); api('/api/posture/stop', {}).catch(() => {}); }
    await polar.disconnect();
    updatePolarButtons();
    setPolarStatus('Disconnected.');
  });

  function recentAverage() {
    if (pl.recent.length < 5) throw new Error('No data from the sensor yet - wait a second and try again.');
    return Kit.average(pl.recent.map(s => s.v));
  }
  $('pvCalUp').addEventListener('click', () => {
    try {
      pl.calib.setUpright(recentAverage());
      $('pvCalMsg').textContent = 'Step 1 saved. Now bend forward and do step 2.';
    } catch (e) { $('pvCalMsg').textContent = e.message; }
    updatePolarButtons();
  });
  $('pvCalFwd').addEventListener('click', () => {
    try {
      const tilt = pl.calib.setForward(recentAverage());
      $('pvCalMsg').textContent = `Calibrated (you bent about ${tilt.toFixed(0)}°)`;
    } catch (e) { $('pvCalMsg').textContent = e.message; }
    updatePolarButtons();
  });

  async function startPolarSession() {
    if (!polar.connected) throw new Error('Connect the Polar H10 first (Live Polar H10 panel below).');
    if (pl.method === 'calibrated' && !pl.calib.ready) throw new Error('Do the 2 calibration steps first (or pick "DBR Posture formula").');
    pl.streaming = false;
    await api('/api/posture/start', { source: 'polar', worker_id: polar.name.replace('Polar ', ''), with_exo: $('pvPolarExo').checked });
    pl.queue = [];
    pl.t0 = null;
    pl.streaming = true;
  }

  function stopPolarStreaming(message) {
    if (!pl.streaming) return;
    pl.streaming = false;
    pl.queue = [];
    if (message) setPolarStatus(message, true);
  }

  // Send what has been collected twice a second (5 readings per request).
  setInterval(() => {
    if (!pl.streaming || !pl.queue.length) return;
    const readings = pl.queue.splice(0);
    api('/api/posture/reading', { source: 'polar', readings })
      .catch(e => stopPolarStreaming(`Stopped sending to the model: ${e.message}`));
  }, 500);

  // ---------------------------------------------------------------- voice
  function primeVoice() {
    // Browsers only allow speech after a click; saying nothing here "unlocks" it.
    if ('speechSynthesis' in window) window.speechSynthesis.speak(new SpeechSynthesisUtterance(''));
  }
  function speak(text) {
    if (!$('pvVoice').checked || !('speechSynthesis' in window)) return;
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 1.0;
    window.speechSynthesis.speak(u);
  }

  // ---------------------------------------------------------------- polling
  function startPolling() {
    if (pollTimer) return;
    const tick = async () => {
      try { render(await api('/api/posture/state')); } catch (e) { $('pvStatus').textContent = `Server not reachable: ${e.message}`; }
    };
    tick();
    pollTimer = setInterval(tick, POLL_MS);
  }
  function stopPolling() { clearInterval(pollTimer); pollTimer = null; }

  // ---------------------------------------------------------------- render
  function render(s) {
    lastState = s;
    $('pvStatus').textContent = s.status + (s.description ? ` - ${s.description}` : '');
    if (!syncedSource) {
      syncedSource = true;
      if (['replay', 'manual', 'polar'].includes(s.source)) setSource(s.source);
    }
    $('pvProgress').parentElement.style.visibility = s.progress != null ? 'visible' : 'hidden';
    $('pvProgress').style.width = s.progress != null ? `${Math.round(s.progress * 100)}%` : '0';
    $('pvWorker').textContent = s.worker_id !== 'unknown' ? `Worker ${s.worker_id} - ${s.with_exo ? 'with' : 'without'} exoskeleton - ${s.model_name}` : '';
    if (s.source === 'manual' && document.activeElement !== $('pvAngle')) {
      $('pvAngle').value = Math.round(s.manual_target);
      $('pvAngleVal').innerHTML = `${Math.round(s.manual_target)}&deg;`;
    }

    const r = s.latest_reading;
    $('pvAngleNow').innerHTML = r ? `${r.angle.toFixed(1)}&deg;` : '--';
    $('pvPostureNow').textContent = r ? `${s.current_posture} right now (${LEVEL_NAME[r.level]} by the 20/45 deg rule)` :
      'waiting for data';

    const p = s.latest_prediction;
    const fc = $('pvForecast');
    if (p) {
      fc.className = `pv-level ${LEVEL_CLASS[p.level]}`;
      fc.textContent = p.level_name;
      const probs = p.probabilities || [];
      $('pvProbs').innerHTML = probs.length ? probs.map((v, i) =>
        `<div class="pv-prob"><span>${LEVEL_NAME[i]}</span><div class="bar"><span style="width:${v * 100}%"></span></div><span>${Math.round(v * 100)}%</span></div>`
      ).join('') + `<div></div><div class="small">* ML forecast: ${p.ml_level_name}</div><div class="small">* Worst angle in the last 2s: ${p.rule_level_name}</div><div class="small">Final = the higher of the two (DBR safety floor)</div>` : '';
    } else {
      fc.className = 'pv-level none';
      fc.textContent = s.buffer_fill ? `collecting ${s.buffer_fill}/20 readings` : '--';
      $('pvProbs').innerHTML = '';
    }

    const n = Math.min(s.high_count, s.streak_to_trigger);
    document.querySelectorAll('#pvDots .pv-dot').forEach((d, i) => d.classList.toggle('on', i < n));
    $('pvStreakText').textContent = s.high_count > s.streak_to_trigger
      ? `${s.high_count} in a row - still High (reminder every 10 more).`
      : 'Resets to 0 on any Low or Medium forecast.';
    $('pvAlertCount').textContent = s.alerts_given;
    const c = s.prediction_counts || {};
    $('pvCounts').innerHTML = `Low: ${c.Low || 0} &middot; Medium: ${c.Medium || 0} &middot; High: ${c.High || 0} forecasts`;

    renderFeedback(s);
    drawChart(s);
  }

  function renderFeedback(s) {
    const sessionKey = `${s.worker_id}|${s.description}`;
    const keys = s.events.map(e => `${e.worker}|${e.t}|${e.kind}`);
    if (seenEvents === null || sessionKey !== lastSession) {
      // First look at this session: announce only events that are new from now on.
      const fresh = sessionKey !== lastSession && lastSession !== null;
      seenEvents = new Set(fresh ? [] : keys);
      lastSession = sessionKey;
      bannerUntil = 0;
    }
    const banner = $('pvBanner');
    s.events.forEach((e, i) => {
      if (seenEvents.has(keys[i])) return;
      seenEvents.add(keys[i]);
      speak(e.message);
      bannerUntil = Date.now() + 6000;
      banner.className = 'pv-banner alert';
      banner.innerHTML = `<span class="big">HIGH RISK - feedback given</span>"${e.message}"<br><span class="small">${e.action} Fired after ${e.high_count} High forecasts in a row.</span>`;
    });
    if (Date.now() > bannerUntil) {
      const p = s.latest_prediction;
      if (p && p.level === 1) {
        banner.className = 'pv-banner medium';
        banner.innerHTML = '<span class="big">Medium risk - no feedback</span>';
      } else if (p && p.level === 2) {
        banner.className = 'pv-banner medium';
        banner.innerHTML = `<span class="big">High forecast ${s.high_count} of ${s.streak_to_trigger}</span>${s.high_count >= s.streak_to_trigger ? 'Feedback already given for this streak.' : 'Waiting for 3 in a row before speaking.'}`;
      } else {
        banner.className = 'pv-banner';
        banner.textContent = p ? 'Low risk - no feedback needed.' : 'No feedback yet. You will only hear something after 3 High forecasts in a row.';
      }
    }
    $('pvLog').innerHTML = s.events.slice().reverse().map(e =>
      `<div class="item"><b>${e.wall_time}</b> - ${e.kind === 'alert' ? 'ALERT' : 'Reminder'} to worker ${e.worker}
       (angle ${e.angle_now}&deg;, ${e.high_count} High in a row)<br>"${e.message}"</div>`
    ).join('') || '<div class="small">Nothing yet.</div>';
  }

  // ---------------------------------------------------------------- chart
  const canvas = $('pvChart');
  const tip = $('pvTip');
  let geom = null;

  function drawChart(s) {
    if (view.hidden) return;
    const dpr = window.devicePixelRatio || 1;
    const W = canvas.clientWidth, H = canvas.clientHeight;
    if (!W) return;
    if (canvas.width !== W * dpr || canvas.height !== H * dpr) { canvas.width = W * dpr; canvas.height = H * dpr; }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    const pad = { l: 44, r: 92, t: 12, b: 62 };
    const plotH = H - pad.t - pad.b, plotW = W - pad.l - pad.r;
    const yMin = -20, yMax = 90;
    const readings = s.readings || [];
    // Fill from the left like a live feed, then scroll once there is more than 30 s of data.
    const tLast = readings.length ? readings[readings.length - 1].t : 0;
    const tMin = readings.length ? Math.max(readings[0].t, tLast - CHART_SECONDS) : 0;
    const tMax = tMin + CHART_SECONDS;
    const x = t => pad.l + ((t - tMin) / CHART_SECONDS) * plotW;
    const y = a => pad.t + (1 - (Math.max(yMin, Math.min(yMax, a)) - yMin) / (yMax - yMin)) * plotH;
    geom = { x, tMin, tMax, pad, plotW };

    // risk bands + labels
    [[yMin, 20, 'rgba(34,197,94,0.06)', 'Good <=20°'], [20, 45, 'rgba(245,158,11,0.08)', 'Bad 20-45°'],
     [45, yMax, 'rgba(239,68,68,0.09)', 'Critical >45°']].forEach(([lo, hi, fill, label]) => {
      ctx.fillStyle = fill;
      ctx.fillRect(pad.l, y(hi), plotW, y(lo) - y(hi));
      ctx.fillStyle = 'rgba(203,213,225,0.85)';
      ctx.font = '11px sans-serif';
      ctx.fillText(label, pad.l + plotW + 8, (y(hi) + y(lo)) / 2 + 4);
    });
    ctx.font = '11px sans-serif';
    [-20, 0, 20, 45, 90].forEach(v => {
      ctx.strokeStyle = v === 20 || v === 45 ? 'rgba(203,213,225,0.35)' : 'rgba(148,163,184,0.12)';
      ctx.beginPath(); ctx.moveTo(pad.l, y(v)); ctx.lineTo(pad.l + plotW, y(v)); ctx.stroke();
      ctx.fillStyle = 'rgba(148,163,184,0.9)';
      ctx.fillText(`${v}°`, 8, y(v) + 4);
    });

    // angle line
    ctx.strokeStyle = '#38bdf8';
    ctx.lineWidth = 2;
    ctx.beginPath();
    let started = false;
    readings.forEach(r => {
      if (r.t < tMin) return;
      if (!started) { ctx.moveTo(x(r.t), y(r.angle)); started = true; } else ctx.lineTo(x(r.t), y(r.angle));
    });
    ctx.stroke();

    // forecast strip: one block per forecast (made every second)
    const stripY = H - pad.b + 14, stripH = 14;
    ctx.fillStyle = 'rgba(148,163,184,0.9)';
    ctx.fillText('Forecast', 2, stripY + 11);
    (s.predictions || []).forEach(p => {
      if (p.t < tMin) return;
      ctx.fillStyle = LEVEL_COLOR[p.level];
      const x0 = x(p.t), x1 = Math.min(x(p.t + 1), pad.l + plotW);
      ctx.fillRect(x0 + 1, stripY, Math.max(1, x1 - x0 - 2), stripH);
      if (p.fired) {
        ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(x0, pad.t); ctx.lineTo(x0, stripY + stripH); ctx.stroke();
        ctx.fillStyle = '#ffffff'; ctx.font = 'bold 11px sans-serif';
        ctx.fillText('feedback', x0 + 4, pad.t + 12);
        ctx.font = '11px sans-serif';
      }
    });
    ctx.fillStyle = 'rgba(148,163,184,0.9)';
    for (let tick = Math.ceil(tMin / 5) * 5; tick <= tMax; tick += 5) {
      ctx.fillText(`${tick}s`, x(tick) - 8, stripY + stripH + 14);
    }
    ctx.fillText(`time (seconds)`, pad.l + plotW - 150, H - 2);
  }

  canvas.addEventListener('mousemove', ev => {
    if (!lastState || !geom || !lastState.readings.length) return;
    const rect = canvas.getBoundingClientRect();
    const t = geom.tMin + ((ev.clientX - rect.left - geom.pad.l) / geom.plotW) * CHART_SECONDS;
    let best = null;
    lastState.readings.forEach(r => { if (!best || Math.abs(r.t - t) < Math.abs(best.t - t)) best = r; });
    const pred = (lastState.predictions || []).filter(p => p.t <= best.t + 0.05).pop();
    tip.style.display = 'block';
    tip.style.left = `${Math.min(ev.clientX - rect.left + 12, rect.width - 220)}px`;
    tip.style.top = `${ev.clientY - rect.top + 12}px`;
    tip.innerHTML = `t = ${best.t.toFixed(1)} s - angle ${best.angle.toFixed(1)}&deg; (${LEVEL_NAME[best.level]})` +
      (pred ? `<br>latest forecast: ${pred.level_name}, ${pred.high_count} High in a row` : '');
  });
  canvas.addEventListener('mouseleave', () => { tip.style.display = 'none'; });
  window.addEventListener('resize', () => lastState && drawChart(lastState));

  // ---------------------------------------------------------------- go
  loadResults();
  showView(location.hash === '#posture' ? 'posture' : 'psych');
  window.addEventListener('hashchange', () => showView(location.hash === '#posture' ? 'posture' : 'psych'));
})();
