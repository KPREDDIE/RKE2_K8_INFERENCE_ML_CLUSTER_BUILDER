"""A stand-in for `python3 -m sglang.launch_server`, for cluster smoke tests only.

It accepts exactly the flags the kit renders, serves the same endpoints, and enforces the
same key rules SGLang 0.5 documents: health and metrics are open, inference needs the API
key, control endpoints need the admin key. Answers are canned; nothing is inferred.
"""
import argparse
import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

parser = argparse.ArgumentParser(allow_abbrev=False)
for flag in ('--model-path', '--served-model-name', '--host', '--dtype', '--reasoning-parser', '--log-level'):
    parser.add_argument(flag, required=True)
for flag in ('--port', '--tp-size', '--context-length', '--max-running-requests'):
    parser.add_argument(flag, required=True, type=int)
parser.add_argument('--mem-fraction-static', required=True, type=float)
parser.add_argument('--enable-metrics', action='store_true', required=True)
parser.add_argument('--max-queued-requests', type=int)
parser.add_argument('--api-key')
parser.add_argument('--admin-api-key')
args = parser.parse_args()
open(args.model_path + '/config.json', 'rb').close()   # fail like a real server if unmounted

ADMIN = ('/flush_cache', '/update_weights_from_disk')
OPEN = ('/health', '/metrics')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def allowed(self):
        if self.path.startswith(OPEN):
            return True
        key = (args.admin_api_key or args.api_key) if self.path.startswith(ADMIN) else args.api_key
        sent = self.headers.get('Authorization', '').removeprefix('Bearer ')
        return not key or hmac.compare_digest(sent, key)

    def reply(self, status, body, kind='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def answer(self):
        size = int(self.headers.get('Content-Length', 0))
        payload = json.loads(self.rfile.read(size) or b'{}')
        if not self.allowed():
            return self.reply(401, b'{"error":"Unauthorized"}')
        if self.path == '/health':
            return self.reply(200, b'')
        if self.path == '/metrics':
            return self.reply(200, b'# TYPE sglang:num_queue_reqs gauge\nsglang:num_queue_reqs{model_name="stub"} 0\n', 'text/plain')
        if self.path == '/v1/models':
            return self.reply(200, json.dumps({'data': [{'id': args.served_model_name}]}).encode())
        if self.path == '/v1/chat/completions':
            text, base = 'SMOKE_OK', {'model': args.served_model_name}
            if payload.get('stream'):
                event = {**base, 'choices': [{'delta': {'content': text}, 'finish_reason': 'stop'}]}
                return self.reply(200, f'data: {json.dumps(event)}\n\ndata: [DONE]\n\n'.encode(), 'text/event-stream')
            return self.reply(200, json.dumps({**base, 'choices': [
                {'message': {'content': text}, 'finish_reason': 'stop'}]}).encode())
        return self.reply(200 if self.path in ADMIN else 404, b'{}')

    do_GET = do_POST = answer


ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
