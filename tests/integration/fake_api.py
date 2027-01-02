"""Answers as api.anthropic.com over HTTPS, and prints the headers of each request as a line of JSON."""

import json
import os
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPLY = {
    "id": "msg_fake",
    "type": "message",
    "role": "assistant",
    "model": "claude-fake",
    "content": [{"type": "text", "text": "hello from the fake API"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 3, "output_tokens": 5},
}
SCRIPT = [json.loads(line) for line in open("/srv/script.jsonl")] if os.path.exists("/srv/script.jsonl") else []


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keeps the connection open, as the real one does

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        # With a script, the reply depends on how many replies the conversation already has.
        said = sum(message["role"] == "assistant" for message in json.loads(body).get("messages", [])) if SCRIPT else 0
        print(json.dumps({"path": self.path, "headers": self.headers.items(), "size": len(body)}), flush=True)
        reply = json.dumps(REPLY | SCRIPT[said] if said < len(SCRIPT) else REPLY).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    do_GET = do_PUT = do_DELETE = do_POST

    def log_message(self, *args: object) -> None:
        pass


server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/srv/tls/api.crt", "/srv/tls/api.key")
server.socket = context.wrap_socket(server.socket, server_side=True)
print("ready", flush=True)
server.serve_forever()
