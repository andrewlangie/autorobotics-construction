from __future__ import annotations

import json
import mimetypes
import threading
import time
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from checkin import CheckinManager
from live_dashboard_backend import LiveDashboardBridge
from polar_status import read_status

ROOT = Path(__file__).resolve().parent.parent  # project root (backend/ is one level down)
FRONTEND = ROOT / 'frontend'
PORT = 8000
LIVE_STREAM_URL = 'http://127.0.0.1:7000/latest'

bridge = LiveDashboardBridge(ROOT / 'dashboard_data.json', live_url=LIVE_STREAM_URL, poll_seconds=5)
bridge.start()

# Closed-loop check-ins (backend/checkin.py): every live minute and every Polar fatigue
# prediction may open a "Quick check" question; answers go to live_output/<worker>/checkins.csv
checkins = CheckinManager()
bridge.on_sample = checkins.observe_live


def _watch_polar_fatigue():
    """polar_coach.py makes one fatigue prediction per minute; pass each one on once."""
    last_minute = None
    while True:
        try:
            status = read_status()
            if status.get('available') and not status.get('stale'):
                minute = int(status.get('minute') or 0)
                if minute != last_minute:
                    last_minute = minute
                    checkins.observe_fatigue(status)
        except Exception as exc:
            print('polar check-in watch failed:', exc)
        time.sleep(10)


threading.Thread(target=_watch_polar_fatigue, daemon=True).start()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FRONTEND), **kwargs)  # only frontend/ is public

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == '/api/dashboard-data':
            return self._send_json(bridge.get_dashboard_data())

        if path == '/api/live-status':
            data = bridge.get_dashboard_data()
            return self._send_json({
                'liveStatus': data.get('liveStatus', {}),
                'liveLatestSample': data.get('liveLatestSample'),
            })

        if path == '/api/polar-status':  # fatigue + posture from backend/polar_coach.py
            return self._send_json(read_status())

        if path == '/api/checkin':  # closed-loop check-ins
            return self._send_json(checkins.state())

        if path == '/':
            self.path = '/psychosocial_dashboard.html'
            return super().do_GET()

        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path != '/api/checkin/answer':
            return self._send_json({'error': 'not found'}, status=404)
        try:
            length = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(length) or b'{}')
            row = checkins.answer(
                question_id=body.get('id'),
                stressed=body.get('stressed'), mind=body.get('mind'), tired=body.get('tired'),
                what=body.get('what', ''), worker=body.get('worker'),
            )
            return self._send_json({'saved': row})
        except (ValueError, LookupError) as exc:
            return self._send_json({'error': str(exc)}, status=400)

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
        super().end_headers()

    def _send_json(self, payload, status=200):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    url = f'http://127.0.0.1:{PORT}/psychosocial_dashboard.html'
    print(f'Serving integrated dashboard at {url}')
    print(f'Expecting live stream at {LIVE_STREAM_URL}')
    try:
        webbrowser.open(url)
    except Exception:
        pass
    ThreadingHTTPServer(('127.0.0.1', PORT), Handler).serve_forever()
