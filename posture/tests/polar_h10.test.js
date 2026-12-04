/* Tests for assets/polar_h10.js (run: node --test posture/tests/polar_h10.test.js,
 * or just `pytest`, which runs this file too). */
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const Kit = require(path.join(__dirname, '..', '..', 'frontend', 'assets', 'polar_h10.js'));
const { createFakePolar } = require('./fake_polar_device.js');

const close = (a, b, tol, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg || ''} expected ${b}, got ${a}`);

function packet(frameType, payload, tsNs = 123456789000n) {
  const bytes = new Uint8Array(10 + payload.length);
  const view = new DataView(bytes.buffer);
  bytes[0] = 0x02;
  view.setBigUint64(1, tsNs, true);
  bytes[9] = frameType;
  bytes.set(payload, 10);
  return view;
}

function int16s(values) {
  const out = new Uint8Array(values.length * 2);
  const v = new DataView(out.buffer);
  values.forEach((x, i) => v.setInt16(i * 2, x, true));
  return out;
}

function packBits(values, nBits) {
  // LSB-first bit packing, two's complement, like Polar's delta frames
  const out = new Uint8Array(Math.ceil((values.length * nBits) / 8));
  let bit = 0;
  values.forEach(val => {
    const u = val < 0 ? val + 2 ** nBits : val;
    for (let i = 0; i < nBits; i++, bit++) if ((u >> i) & 1) out[bit >> 3] |= 1 << (bit & 7);
  });
  return out;
}

// ------------------------------------------------------------ decoding
test('raw 16-bit accelerometer packet decodes to x/y/z in milli-g', () => {
  const f = Kit.parseAccFrame(packet(0x01, int16s([0, 1000, -5, 10, -20, 30])));
  assert.equal(f.timestampNs, 123456789000n);
  assert.deepEqual(f.samples, [[0, 1000, -5], [10, -20, 30]]);
});

test('raw 8-bit and 24-bit packets decode, including negative numbers', () => {
  assert.deepEqual(Kit.parseAccFrame(packet(0x00, new Uint8Array([1, 0xff, 0x80]))).samples, [[1, -1, -128]]);
  const p24 = new Uint8Array([0x40, 0x42, 0x0f, 0xc0, 0xbd, 0xf0, 0, 0, 0]);   // 1,000,000 / -1,000,000 / 0
  assert.deepEqual(Kit.parseAccFrame(packet(0x02, p24)).samples, [[1000000, -1000000, 0]]);
});

test('delta-compressed packet (0x80 flag) rebuilds every sample', () => {
  const ref = int16s([100, 200, -300]);
  const block = new Uint8Array([4, 2, ...packBits([1, -1, 2, -3, 0, 7], 4)]);   // 4-bit deltas, 2 samples
  const f = Kit.parseAccFrame(packet(0x80, new Uint8Array([...ref, ...block])));
  assert.deepEqual(f.samples, [[100, 200, -300], [101, 199, -298], [98, 199, -291]]);
});

test('packets that are not accelerometer data are ignored', () => {
  const ecg = packet(0x01, int16s([1, 2, 3]));
  new Uint8Array(ecg.buffer)[0] = 0x00;
  assert.equal(Kit.parseAccFrame(ecg), null);
});

// ------------------------------------------------------------ 10 Hz averaging
test('50 readings/second are averaged down to 10 readings/second', () => {
  const r = new Kit.Resampler(0.1);
  const out = [];
  for (let i = 0; i < 50; i++) out.push(...r.push(i * 0.02, [i, 0, 0]));
  assert.equal(out.length, 9);                       // the 10th slot is still filling
  assert.deepEqual(out.map(o => o.t), [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]);
  assert.deepEqual(out[0].v, [2, 0, 0]);             // mean of samples 0..4
  assert.deepEqual(out[1].v, [7, 0, 0]);             // mean of samples 5..9
});

// ------------------------------------------------------------ angle
const unit = v => { const n = Math.hypot(...v); return v.map(x => x / n); };
const A = unit([0.3, -0.9, 0.2]);                     // "up" in the crooked sensor's own axes
const B = (() => { const f = [0, 0.2, 1]; const d = f.reduce((s, x, i) => s + x * A[i], 0); return unit(f.map((x, i) => x - d * A[i])); })();
const C = [A[1] * B[2] - A[2] * B[1], A[2] * B[0] - A[0] * B[2], A[0] * B[1] - A[1] * B[0]];   // sideways
const bent = (deg, g = 1000) => { const t = (deg * Math.PI) / 180; return A.map((a, i) => g * (Math.cos(t) * a + Math.sin(t) * B[i])); };

test('calibration gives the true bending angle however the sensor is worn', () => {
  const c = new Kit.Calibration();
  c.setUpright(bent(0));
  close(c.setForward(bent(45)), 45, 0.01, 'detected bend');
  for (const deg of [-20, 0, 10, 20, 30, 45, 65, 90]) close(c.angle(bent(deg, 985)), deg, 1e-6, `angle ${deg}`);
});

test('leaning sideways barely changes the forward-bending angle', () => {
  const c = new Kit.Calibration();
  c.setUpright(bent(0));
  c.setForward(bent(45));
  const t = (25 * Math.PI) / 180;
  close(c.angle(A.map((a, i) => 1000 * (Math.cos(t) * a + Math.sin(t) * C[i]))), 0, 1e-6, 'sideways');
});

test('calibration refuses a step-2 bend that is too small, and needs step 1 first', () => {
  const c = new Kit.Calibration();
  assert.throws(() => c.setForward(bent(45)), /step 1/);
  c.setUpright(bent(0));
  assert.throws(() => c.setForward(bent(8)), /bend further/);
  assert.equal(c.ready, false);
  assert.equal(c.angle(bent(30)), null);
});

test('DBR sheet formula matches the Python version', () => {
  close(Kit.dbrPitch([500, 0, 866.025]), 30, 1e-3);
  close(Kit.dbrPitch([-1000, 0, 0]), -90, 1e-9);
});

// ------------------------------------------------------------ device (fake sensor)
function withFakeBluetooth(fake) {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  Object.defineProperty(globalThis, 'navigator', { value: { bluetooth: fake.bluetooth }, configurable: true });
  return () => { if (prev) Object.defineProperty(globalThis, 'navigator', prev); else delete globalThis.navigator; };
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

test('connects, sends the correct start command, and streams samples', async () => {
  const fake = createFakePolar({ angle: 30 });
  const restore = withFakeBluetooth(fake);
  try {
    const got = [];
    let battery = null;
    const h10 = new Kit.PolarH10({ onSamples: s => got.push(...s), onBattery: b => { battery = b; } });
    await h10.connect();
    assert.equal(h10.sampleRate, 50);
    assert.deepEqual(fake.state.writes[0], [0x02, 0x02, 0x00, 0x01, 50, 0, 0x01, 0x01, 16, 0, 0x02, 0x01, 4, 0]);
    await sleep(450);
    assert.ok(got.length >= 10, `only ${got.length} samples`);
    const dts = got.slice(1).map((s, i) => s.t - got[i].t);
    dts.forEach(dt => close(dt, 0.02, 1e-6, 'sample spacing'));
    close(Math.hypot(...got[0].v), 1000, 15, 'gravity');
    assert.equal(battery, 87);
    await h10.disconnect();
    assert.equal(h10.connected, false);
    assert.deepEqual(fake.state.writes[fake.state.writes.length - 1], [0x03, 0x02]);
  } finally { fake.stop(); restore(); }
});

test('falls back to another sample rate if the sensor rejects 50 Hz', async () => {
  const fake = createFakePolar({ rejectRates: [50] });
  const restore = withFakeBluetooth(fake);
  try {
    const h10 = new Kit.PolarH10();
    await h10.connect();
    assert.equal(h10.sampleRate, 100);
    await h10.disconnect();
  } finally { fake.stop(); restore(); }
});

test('reports a lost connection', async () => {
  const fake = createFakePolar();
  const restore = withFakeBluetooth(fake);
  try {
    let lost = false;
    const h10 = new Kit.PolarH10({ onDisconnect: () => { lost = true; } });
    await h10.connect();
    fake.dropConnection();
    assert.equal(lost, true);
    assert.equal(h10.connected, false);
  } finally { fake.stop(); restore(); }
});

test('end to end: fake sensor -> 10 Hz -> calibrated angle', async () => {
  const fake = createFakePolar({ angle: 0 });
  const restore = withFakeBluetooth(fake);
  try {
    const recent = [];
    const readings = [];
    const rs = new Kit.Resampler(0.1);
    const h10 = new Kit.PolarH10({ onSamples: s => s.forEach(x => { recent.push(x.v); readings.push(...rs.push(x.t, x.v)); }) });
    await h10.connect();
    await sleep(300);
    const c = new Kit.Calibration();
    c.setUpright(Kit.average(recent.splice(0)));
    fake.setAngle(45);
    await sleep(300);
    c.setForward(Kit.average(recent.splice(-5)));
    fake.setAngle(65);
    await sleep(400);
    const last = readings[readings.length - 2];
    close(c.angle(last.v), 65, 2, 'angle at 65 deg');
    await h10.disconnect();
  } finally { fake.stop(); restore(); }
});
