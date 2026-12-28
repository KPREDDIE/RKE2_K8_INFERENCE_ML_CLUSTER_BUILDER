"""Expose only the inference API on 30002; SGLang itself stays unreachable on 30000.

Why: SGLang's /server_info returns its start-up settings, including the ADMIN key, to
anyone holding the ordinary API key. With that key a client could replace the model. This
sidecar forwards an exact list of paths and answers 404 for everything else.

It does not check keys (SGLang does), log requests, or keep any prompt or answer.
"""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ALLOWED = {('GET', '/v1/models'), ('GET', '/metrics'),
           ('POST', '/v1/chat/completions'), ('POST', '/v1/completions')}
UPSTREAM = ('127.0.0.1', 30000)
MAX_REQUEST_BYTES = 8 * 1024 * 1024
UPSTREAM_TIMEOUT = 900   # seconds of silence before giving up on a slow answer


class Handler(BaseHTTPRequestHandler):
    timeout = 60         # an idle or trickling client must not hold a thread forever

    def log_message(self, *args):
        pass

    def forward(self):
        # Compare the raw path: no query strings, encoding tricks or absolute URLs.
        if (self.command, self.path) not in ALLOWED:
            return self.send_error(404)
        length = self.headers.get('Content-Length', '0')
        if 'Transfer-Encoding' in self.headers or not length.isascii() or not length.isdigit():
            return self.send_error(411)
        if int(length) > MAX_REQUEST_BYTES:
            return self.send_error(413)
        body = self.rfile.read(int(length))
        headers = {name: self.headers[name] for name in ('Authorization', 'Content-Type', 'Accept')
                   if name in self.headers}
        upstream = http.client.HTTPConnection(*UPSTREAM, timeout=UPSTREAM_TIMEOUT)
        try:
            try:
                upstream.request(self.command, self.path, body, headers)
                response = upstream.getresponse()
            except OSError:
                return self.send_error(502)
            self.send_response(response.status)
            self.send_header('Content-Type', response.getheader('Content-Type', 'application/json'))
            self.end_headers()
            # read1 passes tokens on as they arrive. If the client leaves, the write fails,
            # the upstream connection closes, and SGLang stops generating.
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            self.close_connection = True
        finally:
            upstream.close()

    do_GET = do_POST = forward


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


if __name__ == '__main__':
    Server(('0.0.0.0', 30002), Handler).serve_forever()
