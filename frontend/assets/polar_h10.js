/* Live Polar H10 sensor connection (Web Bluetooth, Google Chrome / Edge).
 *
 * The H10 streams its accelerometer (x, y, z in milli-g) over Polar's "PMD"
 * Bluetooth service. This file:
 *   1. connects and starts the accelerometer stream        (PolarH10)
 *   2. decodes the data packets into x/y/z samples         (parseAccFrame)
 *   3. averages them down to 10 readings per second,
 *      the rate the posture model was trained on          (Resampler)
 *   4. turns x/y/z into a forward-bending angle            (Calibration, dbrPitch)
 *
 * Protocol details follow Polar's BLE SDK documentation; the connection flow was
 * cross-checked against github.com/yhzhao343/polar-h10-visualizer.
 */
(function (root) {
  const PMD_SERVICE = 'fb005c80-02e7-f387-1cad-8acd2d8df0c8';
  const PMD_CONTROL = 'fb005c81-02e7-f387-1cad-8acd2d8df0c8';
  const PMD_DATA = 'fb005c82-02e7-f387-1cad-8acd2d8df0c8';
  const MEASUREMENT_ACC = 0x02;
  const OP_START = 0x02;
  const OP_STOP = 0x03;
  const ERRORS = ['SUCCESS', 'INVALID OP CODE', 'INVALID MEASUREMENT TYPE', 'NOT SUPPORTED', 'INVALID LENGTH',
    'INVALID PARAMETER', 'ALREADY IN STATE', 'INVALID RESOLUTION', 'INVALID SAMPLE RATE', 'INVALID RANGE',
    'INVALID MTU', 'INVALID NUMBER OF CHANNELS', 'INVALID STATE', 'DEVICE IN CHARGER'];
  const ALREADY_IN_STATE = 6;
  const INVALID_SAMPLE_RATE = 8;
  const SAMPLE_RATES_TO_TRY = [50, 100, 200, 25];   // H10 supports 25/50/100/200 Hz; 50 is plenty for posture
  const RANGE_G = 4;
  const RESOLUTION_BITS = 16;

  // ------------------------------------------------------------ decoding
  function readSignedLE(bytes, offset, nBytes) {
    let v = 0;
    for (let i = 0; i < nBytes; i++) v |= bytes[offset + i] << (8 * i);
    const bits = 8 * nBytes;
    return bits < 32 && (v & (1 << (bits - 1))) ? v - (1 << bits) : v;
  }

  function readSignedBits(bytes, bitOffset, nBits) {
    if (nBits === 0) return 0;
    let v = 0;
    for (let i = 0; i < nBits; i++) {
      const pos = bitOffset + i;
      if ((bytes[pos >> 3] >> (pos & 7)) & 1) v |= 1 << i;
    }
    return v & (1 << (nBits - 1)) ? v - 2 ** nBits : v;
  }

  /* One PMD data packet -> {timestampNs, frameType, samples: [[x, y, z], ...]} in milli-g.
   * Packet layout: [type][8-byte timestamp of the LAST sample, ns][frame type][payload].
   * Frame types 0/1/2 = raw 8/16/24-bit samples. Bit 0x80 set = delta-compressed. */
  function parseAccFrame(view) {
    const bytes = new Uint8Array(view.buffer, view.byteOffset, view.byteLength);
    if (bytes.length < 10 || bytes[0] !== MEASUREMENT_ACC) return null;
    const timestampNs = view.getBigUint64(1, true);
    const frameType = bytes[9];
    const payload = bytes.subarray(10);
    const samples = [];
    if (frameType & 0x80) {
      const refBytes = Math.ceil(RESOLUTION_BITS / 8);
      let off = 0;
      let last = [0, 1, 2].map(c => readSignedLE(payload, c * refBytes, refBytes));
      off = 3 * refBytes;
      samples.push(last);
      while (off + 2 <= payload.length) {
        const deltaBits = payload[off];
        const count = payload[off + 1];
        off += 2;
        const len = Math.ceil((count * deltaBits * 3) / 8);
        if (off + len > payload.length) break;
        const chunk = payload.subarray(off, off + len);
        let bit = 0;
        for (let s = 0; s < count; s++) {
          const next = last.map(v => { const d = readSignedBits(chunk, bit, deltaBits); bit += deltaBits; return v + d; });
          samples.push(next);
          last = next;
        }
        off += len;
      }
    } else {
      const step = [1, 2, 3][frameType];
      if (!step) throw new Error(`Unsupported accelerometer frame type ${frameType}`);
      for (let off = 0; off + 3 * step <= payload.length; off += 3 * step) {
        samples.push([0, 1, 2].map(c => readSignedLE(payload, off + c * step, step)));
      }
    }
    return { timestampNs, frameType, samples };
  }

  // ------------------------------------------------------------ 10 Hz averaging
  /* Averages samples into fixed 0.1 s time slots and emits one reading per slot. */
  class Resampler {
    constructor(periodS = 0.1) { this.period = periodS; this.reset(); }
    reset() { this.slot = null; this.sum = [0, 0, 0]; this.n = 0; }
    push(t, v) {
      const out = [];
      const slot = Math.floor(t / this.period + 1e-9);
      if (this.slot !== null && slot !== this.slot) {
        out.push(this._emit());
        if (slot < this.slot) this.reset();      // clock jumped back (reconnect): start over
      }
      if (this.slot === null || slot !== this.slot) { this.slot = slot; this.sum = [0, 0, 0]; this.n = 0; }
      for (let i = 0; i < 3; i++) this.sum[i] += v[i];
      this.n += 1;
      return out;
    }
    _emit() {
      return { t: Math.round(this.slot * this.period * 1000) / 1000, v: this.sum.map(s => s / this.n) };
    }
  }

  // ------------------------------------------------------------ angle
  const norm = v => Math.hypot(v[0], v[1], v[2]);
  const unit = v => { const n = norm(v); return v.map(x => x / n); };
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const DEG = 180 / Math.PI;

  /* Formula from DBR Posture: Pitch = atan2(Ax, sqrt(Ay^2 + Az^2)). */
  function dbrPitch(v) {
    return Math.atan2(v[0], Math.hypot(v[1], v[2])) * DEG;
  }

  /* Two-step calibration, so the angle is right however the sensor sits:
   *   1. worker stands upright      -> that direction of gravity = 0 deg
   *   2. worker bends forward       -> tells us which way "forward" is
   * Angle = how far gravity has rotated from upright towards forward.
   * Leaning back gives a negative angle; twisting sideways barely changes it. */
  class Calibration {
    constructor() { this.up = null; this.fwd = null; }
    get ready() { return Boolean(this.up && this.fwd); }
    setUpright(v) { this.up = unit(v); this.fwd = null; }
    setForward(v) {
      if (!this.up) throw new Error('Do step 1 (stand upright) first.');
      const u = unit(v);
      const along = dot(u, this.up);
      const perp = u.map((x, i) => x - along * this.up[i]);
      const tilt = Math.atan2(norm(perp), along) * DEG;
      if (tilt < 15) throw new Error(`Only ${tilt.toFixed(0)} degrees of bend detected - bend further forward (about 45 degrees) and try again.`);
      this.fwd = unit(perp);
      return tilt;
    }
    angle(v) {
      if (!this.ready) return null;
      const u = unit(v);
      return Math.atan2(dot(u, this.fwd), dot(u, this.up)) * DEG;
    }
    toJSON() { return { up: this.up, fwd: this.fwd }; }
  }

  function average(vectors) {
    const s = [0, 0, 0];
    vectors.forEach(v => { s[0] += v[0]; s[1] += v[1]; s[2] += v[2]; });
    return s.map(x => x / vectors.length);
  }

  // ------------------------------------------------------------ device
  /* Callbacks:  onSamples([{t, v:[x,y,z]}])  t = sensor clock in seconds
   *             onStatus(text)   onBattery(percent)   onDisconnect() */
  class PolarH10 {
    constructor(callbacks = {}) {
      this.cb = callbacks;
      this.device = null;
      this.ctrl = null;
      this.data = null;
      this.sampleRate = null;
      this.lastFrameT = null;
      this.pending = null;
      this._onData = this._onData.bind(this);
      this._onCtrl = this._onCtrl.bind(this);
      this._onGone = this._onGone.bind(this);
    }

    static supported() { return typeof navigator !== 'undefined' && Boolean(navigator.bluetooth); }
    get connected() { return Boolean(this.device && this.device.gatt && this.device.gatt.connected && this.data); }
    get name() { return this.device ? this.device.name || 'Polar H10' : ''; }

    _status(t) { if (this.cb.onStatus) this.cb.onStatus(t); }

    /* Must be called from a click (browser rule). Re-uses the last device if we have one. */
    async connect() {
      if (!PolarH10.supported()) {
        throw new Error('This browser cannot use Bluetooth. Open the dashboard in Google Chrome.');
      }
      if (!this.device) {
        this._status('Choose your Polar H10 in the pop-up...');
        this.device = await navigator.bluetooth.requestDevice({
          filters: [{ namePrefix: 'Polar' }],
          optionalServices: [PMD_SERVICE, 'battery_service'],
        });
        this.device.addEventListener('gattserverdisconnected', this._onGone);
      }
      this._status(`Connecting to ${this.name}...`);
      const server = await this.device.gatt.connect();
      let pmd;
      try {
        pmd = await server.getPrimaryService(PMD_SERVICE);
      } catch (e) {
        throw new Error(`${this.name} has no accelerometer stream. A Polar H10 is needed (H9/H7 sensors cannot do this).`);
      }
      this.ctrl = await pmd.getCharacteristic(PMD_CONTROL);
      this.data = await pmd.getCharacteristic(PMD_DATA);
      try {
        this.ctrl.addEventListener('characteristicvaluechanged', this._onCtrl);
        await this.ctrl.startNotifications();
        this.data.addEventListener('characteristicvaluechanged', this._onData);
        await this.data.startNotifications();
      } catch (e) {
        this.data = null;
        throw new Error('The sensor refused the data connection. Pair it in macOS first (System Settings > Bluetooth > ' +
          `Polar H10 > Connect), then click Connect again. (${e.message})`);
      }
      this._readBattery(server);
      await this._startAcc();
      this._status(`Connected to ${this.name} - accelerometer streaming at ${this.sampleRate} Hz.`);
    }

    async _readBattery(server) {
      try {
        const svc = await server.getPrimaryService('battery_service');
        const ch = await svc.getCharacteristic('battery_level');
        const v = await ch.readValue();
        if (this.cb.onBattery) this.cb.onBattery(v.getUint8(0));
      } catch (e) { /* battery is optional */ }
    }

    async _command(bytes, label) {
      const reply = new Promise((resolve, reject) => {
        const timer = setTimeout(() => { this.pending = null; reject(new Error(`${label}: the sensor did not answer.`)); }, 5000);
        this.pending = v => { clearTimeout(timer); this.pending = null; resolve(v); };
      });
      const buf = new Uint8Array(bytes);
      if (this.ctrl.writeValueWithResponse) await this.ctrl.writeValueWithResponse(buf);
      else await this.ctrl.writeValue(buf);
      return reply;
    }

    _onCtrl(ev) {
      const v = ev.target.value;
      // Replies look like [0xF0, op code, measurement type, error code, ...]
      if (v.byteLength >= 4 && v.getUint8(0) === 0xf0 && this.pending) this.pending(v);
    }

    async _startAcc() {
      for (const rate of SAMPLE_RATES_TO_TRY) {
        const cmd = [OP_START, MEASUREMENT_ACC,
          0x00, 0x01, rate & 0xff, rate >> 8,                        // sample rate
          0x01, 0x01, RESOLUTION_BITS & 0xff, RESOLUTION_BITS >> 8,  // resolution
          0x02, 0x01, RANGE_G & 0xff, RANGE_G >> 8];                 // range (+/- g)
        const reply = await this._command(cmd, 'Start accelerometer');
        const err = reply.getUint8(3);
        if (err === 0 || err === ALREADY_IN_STATE) {
          this.sampleRate = rate;
          this.lastFrameT = null;
          return;
        }
        if (err === 13) throw new Error('The sensor is on its charger. Unplug it and wear it.');
        if (err !== INVALID_SAMPLE_RATE) throw new Error(`The sensor rejected the accelerometer request: ${ERRORS[err] || err}`);
      }
      throw new Error('The sensor did not accept any accelerometer sample rate.');
    }

    _onData(ev) {
      let frame;
      try { frame = parseAccFrame(ev.target.value); } catch (e) { this._status(e.message); return; }
      if (!frame || !frame.samples.length) return;
      const n = frame.samples.length;
      const tLast = Number(frame.timestampNs / 1000n) / 1e6;
      const nominal = 1 / this.sampleRate;
      // The timestamp belongs to the last sample; space the others evenly before it.
      let dt = this.lastFrameT !== null ? (tLast - this.lastFrameT) / n : nominal;
      if (!(dt > nominal * 0.5 && dt < nominal * 1.5)) dt = nominal;
      this.lastFrameT = tLast;
      if (this.cb.onSamples) this.cb.onSamples(frame.samples.map((v, i) => ({ t: tLast - (n - 1 - i) * dt, v })));
    }

    _onGone() {
      this.data = null;
      this.ctrl = null;
      if (this.cb.onDisconnect) this.cb.onDisconnect();
    }

    async disconnect() {
      const dev = this.device;
      try { if (this.connected) await this._command([OP_STOP, MEASUREMENT_ACC], 'Stop accelerometer'); } catch (e) { /* ignore */ }
      if (dev && dev.gatt && dev.gatt.connected) dev.gatt.disconnect();
      this.data = null;
      this.ctrl = null;
    }
  }

  const api = { PolarH10, parseAccFrame, Resampler, Calibration, dbrPitch, average, PMD_SERVICE, PMD_CONTROL, PMD_DATA };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.PolarH10Kit = api;
})(typeof window !== 'undefined' ? window : globalThis);
