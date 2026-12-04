/* A pretend Polar H10 for tests (no hardware needed).
 *
 * It imitates the parts of Chrome's Web Bluetooth API that assets/polar_h10.js uses,
 * answers the "start accelerometer" command like a real sensor, and streams
 * 16-bit accelerometer packets for whatever bending angle the test sets.
 *
 * The sensor is deliberately "worn crooked": gravity is NOT along a single axis,
 * so the test also proves the calibration works for any sensor position.
 *
 * Node:     const fake = require('./fake_polar_device.js').createFakePolar(opts)
 * Browser:  window.installFakePolar(opts)  -> replaces navigator.bluetooth
 */
(function (root) {
  const PMD_SERVICE = 'fb005c80-02e7-f387-1cad-8acd2d8df0c8';
  const PMD_CONTROL = 'fb005c81-02e7-f387-1cad-8acd2d8df0c8';
  const PMD_DATA = 'fb005c82-02e7-f387-1cad-8acd2d8df0c8';

  const unit = v => { const n = Math.hypot(...v); return v.map(x => x / n); };
  const UPRIGHT = unit([0.25, -0.93, 0.27]);                  // crooked sensor
  const FORWARD = (() => {                                      // perpendicular to UPRIGHT
    const f = [0.1, 0.3, 0.95];
    const d = f[0] * UPRIGHT[0] + f[1] * UPRIGHT[1] + f[2] * UPRIGHT[2];
    return unit(f.map((x, i) => x - d * UPRIGHT[i]));
  })();

  class FakeCharacteristic extends EventTarget {
    constructor(onWrite) { super(); this.value = null; this.onWrite = onWrite; this.notifying = false; }
    async startNotifications() { this.notifying = true; return this; }
    async stopNotifications() { this.notifying = false; return this; }
    async writeValueWithResponse(buf) { if (this.onWrite) this.onWrite(new Uint8Array(buf.buffer || buf)); }
    emit(bytes) {
      if (!this.notifying) return;
      this.value = new DataView(bytes.buffer);
      this.dispatchEvent(new Event('characteristicvaluechanged'));
    }
  }

  function createFakePolar(opts = {}) {
    const rejectRates = opts.rejectRates || [];
    const samplesPerFrame = opts.samplesPerFrame || 10;
    const state = { angle: opts.angle || 0, rate: null, timer: null, tNs: 700000000000000000n, writes: [] };

    const ctrl = new FakeCharacteristic(bytes => {
      state.writes.push(Array.from(bytes));
      const op = bytes[0];
      let err = 0;
      if (op === 0x02 && bytes[1] === 0x02) {
        const rate = bytes[4] | (bytes[5] << 8);
        if (rejectRates.includes(rate)) err = 8;
        else startStream(rate);
      } else if (op === 0x03) {
        stopStream();
      }
      setTimeout(() => ctrl.emit(new Uint8Array([0xf0, op, 0x02, err, 0x00])), 5);
    });
    const data = new FakeCharacteristic();
    const battery = { readValue: async () => new DataView(new Uint8Array([87]).buffer) };

    function sampleNow() {
      const th = (state.angle * Math.PI) / 180;
      return [0, 1, 2].map(i => Math.round(1000 * (Math.cos(th) * UPRIGHT[i] + Math.sin(th) * FORWARD[i]) + (Math.random() - 0.5) * 8));
    }
    function startStream(rate) {
      stopStream();
      state.rate = rate;
      const stepNs = BigInt(Math.round(1e9 / rate));
      state.timer = setInterval(() => {
        const bytes = new Uint8Array(10 + samplesPerFrame * 6);
        const view = new DataView(bytes.buffer);
        bytes[0] = 0x02;
        state.tNs += stepNs * BigInt(samplesPerFrame);
        view.setBigUint64(1, state.tNs, true);
        bytes[9] = 0x01;
        for (let s = 0; s < samplesPerFrame; s++) {
          sampleNow().forEach((v, c) => view.setInt16(10 + s * 6 + c * 2, v, true));
        }
        data.emit(bytes);
      }, (1000 * samplesPerFrame) / rate);
    }
    function stopStream() { if (state.timer) clearInterval(state.timer); state.timer = null; }

    const device = new EventTarget();
    device.name = 'Polar H10 FAKE1234';
    device.gatt = {
      connected: false,
      async connect() {
        this.connected = true;
        return {
          connected: true,
          async getPrimaryService(uuid) {
            if (uuid === PMD_SERVICE) {
              return { async getCharacteristic(c) { return c === PMD_CONTROL ? ctrl : c === PMD_DATA ? data : Promise.reject(new Error('no such characteristic')); } };
            }
            if (uuid === 'battery_service') return { async getCharacteristic() { return battery; } };
            throw new Error('NotFoundError: no such service');
          },
        };
      },
      disconnect() {
        stopStream();
        this.connected = false;
        device.dispatchEvent(new Event('gattserverdisconnected'));
      },
    };

    return {
      bluetooth: { async requestDevice() { return device; } },
      device,
      state,
      setAngle(a) { state.angle = a; },
      dropConnection() { device.gatt.disconnect(); },
      stop: stopStream,
    };
  }

  function installFakePolar(opts) {
    const fake = createFakePolar(opts);
    Object.defineProperty(navigator, 'bluetooth', { value: fake.bluetooth, configurable: true });
    root.fakePolar = fake;
    return fake;
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = { createFakePolar };
  else root.installFakePolar = installFakePolar;
})(typeof window !== 'undefined' ? window : globalThis);
