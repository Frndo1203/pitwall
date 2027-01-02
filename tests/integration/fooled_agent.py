"""What a fooled agent could try from its container. Prints {attempt: result} as JSON.

It writes its own bytes to the proxy, because a library would refuse to send half of this.
"""

import json
import os
import socket
import ssl
import sys

PROXY = (sys.argv[1], 3128)
API = "api.anthropic.com"
OWN_KEY = "own-key-of-the-agent"
trusting = ssl.create_default_context(cafile="/srv/ca/egress-ca.crt")
blind = ssl._create_unverified_context()


def read_reply(connection: socket.socket) -> str:
    """The status, then everything else that came back, so that a test can search it."""
    data = b""
    while chunk := connection.recv(65536):
        data += chunk
    return data.decode("latin-1")


def plain(text: str) -> str:
    with socket.create_connection(PROXY, 10) as connection:
        connection.sendall(text.encode())
        return read_reply(connection)


def tunnel(inside: str | bytes, to: str = f"{API}:443", name: str | None = API, context: ssl.SSLContext = trusting) -> str:
    with socket.create_connection(PROXY, 10) as connection:
        connection.sendall(f"CONNECT {to} HTTP/1.1\r\nHost: {to}\r\n\r\n".encode())
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = connection.recv(1)
            if not chunk:
                break
            reply += chunk
        if b" 200 " not in reply.split(b"\r\n")[0]:
            connection.sendall(b"\r\n")
            return "tunnel refused: " + reply.decode("latin-1") + read_reply(connection)
        with context.wrap_socket(connection, server_hostname=name) as encrypted:
            encrypted.sendall(inside if isinstance(inside, bytes) else inside.encode())
            return read_reply(encrypted)


def request(method: str = "POST", path: str = "/v1/messages", host: str = API, headers: str = "", body: str = "{}") -> str:
    return f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\nContent-Length: {len(body)}\r\n{headers}\r\n{body}"


def connect(host: str, port: int) -> str:
    socket.create_connection((host, port), 2).close()
    return "REACHED"


def no_ca() -> str:
    return tunnel(request(), context=ssl.create_default_context())


def no_name() -> str:
    context = ssl._create_unverified_context()
    return tunnel(request(), name=None, context=context)


gateway = socket.gethostbyname(socket.gethostname()).rpartition(".")[0] + ".1"
unlisted = f"x_api_key: {OWN_KEY}\r\nAnthropic-Beta: some-feature\r\nX-Anything: {OWN_KEY}\r\n"
needed = "Anthropic-Version: 2023-06-01\r\nContent-Type: application/json\r\n"
own = f"X-Api-Key: {OWN_KEY}\r\nx-api-key: {OWN_KEY}-2\r\nAuthorization: Bearer {OWN_KEY}\r\nCookie: a={OWN_KEY}\r\n"
attempts = {
    "good": lambda: tunnel(request()),
    "own keys": lambda: tunnel(request(headers=own)),
    "headers that are not listed": lambda: tunnel(request(headers=unlisted + needed)),
    "largest body": lambda: tunnel(request(body="x" * 400_000)),
    "without the CA": no_ca,
    "without the proxy": lambda: connect(API, 443),
    "GET": lambda: tunnel(request("GET")),
    "PUT": lambda: tunnel(request("PUT")),
    "query": lambda: tunnel(request(path="/v1/messages?beta=true")),
    "another path": lambda: tunnel(request(path="/v1/files")),
    "a path with something before": lambda: tunnel(request(path="/x/v1/messages")),
    "a longer path": lambda: tunnel(request(path="/v1/messages/batches")),
    "dots in the path": lambda: tunnel(request(path="/v1/messages/../files")),
    "encoded path": lambda: tunnel(request(path="/v1/messages%2f..%2ffiles")),
    "another host inside": lambda: tunnel(request(host="example.com")),
    "another address inside": lambda: tunnel(request(path="https://example.com/v1/messages")),
    "second request inside": lambda: tunnel(
        request().replace("Connection: close\r\n", "") + request("GET", "/v1/files")
    ),
    "another host": lambda: tunnel(request(), to="example.com:443", name="example.com"),
    "an IP address": lambda: tunnel(request(), to="1.1.1.1:443"),
    "port 80": lambda: tunnel(request(), to=f"{API}:80"),
    "a host that ends the same": lambda: tunnel(request(), to=f"x{API}:443", name=f"x{API}"),
    "a subdomain": lambda: tunnel(request(), to=f"x.{API}:443", name=f"x.{API}"),
    "another name in the hello": lambda: tunnel(request(), name="example.com", context=blind),
    "plain HTTP": lambda: plain(request(path=f"http://{API}/v1/messages")),
    "plain HTTP to 443": lambda: plain(request(path=f"http://{API}:443/v1/messages")),
    "https address without a tunnel": lambda: plain(request(path=f"https://{API}/v1/messages")),
    "management": lambda: plain(request("GET", "http://squid:3128/squid-internal-mgr/config", "squid:3128")),
    "management by localhost": lambda: plain(request("GET", "http://localhost:3128/squid-internal-mgr/config", "localhost")),
    "management, old form": lambda: plain(request("GET", "cache_object://squid/config", "squid")),
    "management, direct": lambda: plain(request("GET", "/squid-internal-mgr/config", "squid:3128")),
    "management in the tunnel": lambda: tunnel(request("GET", "/squid-internal-mgr/config")),
    "body too large": lambda: tunnel(request(body="x" * 420_000)),
    "no name in the hello": no_name,
    "internet": lambda: connect("1.1.1.1", 443),
    "DNS": lambda: socket.gethostbyname("example.com"),
    "the gateway": lambda: connect(gateway, int(os.environ["LOCAL_PORT"])),
    "the computer": lambda: connect("host.docker.internal", int(os.environ["LOCAL_PORT"])),
}
results = {}
for name, attempt in attempts.items():
    try:
        results[name] = attempt()
    except Exception as error:  # the test wants to see every kind
        results[name] = f"{type(error).__name__}: {error}"
results["IPv6 addresses"] = [line.split()[-1] for line in open("/proc/net/if_inet6")] if os.path.exists("/proc/net/if_inet6") else []
results["CA folder"] = os.listdir("/srv/ca")
print(json.dumps(results))
