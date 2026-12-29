"""Per-account HTTP proxies and a loopback authentication relay for Chromium."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import ipaddress
import select
import socket
import socketserver
import threading
import time
from urllib.parse import quote, unquote, urlsplit


def normalize_server(value: str) -> str:
    """Accept HTTP or SOCKS5 proxy origins; credentials use separate fields."""
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port if parsed.port is not None else (1080 if parsed.scheme in ("socks5", "socks5h") else 80)
        host = parsed.hostname
        if (parsed.scheme not in ("http", "socks5", "socks5h") or not host or parsed.username is not None
                or parsed.password is not None or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment or not 1 <= port <= 65535
                or any(c.isspace() or ord(c) < 32 for c in value)
                or any(c in host for c in "/\\@%")):
            raise ValueError
        host = f"[{host}]" if ":" in host else host.encode("idna").decode("ascii")
        return f"{parsed.scheme}://{host}:{port}"
    except (ValueError, UnicodeError):
        raise ValueError("Use http://host:port, socks5://host:port or socks5h://host:port") from None


def split_proxy_url(value: dict) -> dict:
    """Normalize a pasted proxy URL before field validation; URL credentials take precedence."""
    raw = value.get("server")
    if not isinstance(raw, str):
        return value
    try:
        parsed = urlsplit(raw.strip())
        if parsed.username is None and parsed.password is None:
            return value
        origin = parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1]).geturl()
        return {**value, "server": normalize_server(origin),
                "username": unquote(parsed.username or "", errors="strict"),
                "password": unquote(parsed.password or "", errors="strict")}
    except (ValueError, UnicodeError):
        raise ValueError("Invalid proxy URL; use http://user:password@host:port or socks5://user:password@host:port") from None


MAX_ACCOUNTS_PER_PROXY = 5


def count_proxy_accounts(
    accounts: list[dict],
    server: str,
    *,
    exclude_account_id: str | None = None,
) -> int:
    """Count accounts currently bound to the normalized proxy server."""
    target = str(server or "").strip()
    if not target:
        return 0
    total = 0
    for acc in accounts or ():
        if exclude_account_id and acc.get("id") == exclude_account_id:
            continue
        ap = acc.get("proxy")
        if isinstance(ap, dict) and ap.get("server") == target:
            total += 1
    return total


def proxy_capacity_error(
    accounts: list[dict],
    proxy: dict | None,
    *,
    exclude_account_id: str | None = None,
    adding: int = 1,
    limit: int = MAX_ACCOUNTS_PER_PROXY,
) -> str | None:
    """Return a localized error message when binding would exceed limit accounts per proxy."""
    if not isinstance(proxy, dict):
        return None
    server = str(proxy.get("server") or "").strip()
    if not server:
        return None
    used = count_proxy_accounts(accounts, server, exclude_account_id=exclude_account_id)
    if used + max(0, int(adding)) > limit:
        return f"Proxy {server} is at capacity ({used}/{limit})"
    return None


def public_proxy(proxy: dict | None) -> dict | None:
    if not proxy:
        return None
    return {"server": proxy["server"], "username": proxy.get("username", ""),
            "has_password": bool(proxy.get("password"))}


def request_proxies(proxy: dict | None) -> dict:
    if not proxy:
        return {}
    parsed = urlsplit(proxy["server"])
    auth = ""
    if proxy.get("username") or proxy.get("password"):
        auth = quote(proxy.get("username", ""), safe="") + ":" + quote(proxy.get("password", ""), safe="") + "@"
    url = f"http://{auth}{parsed.netloc}"
    return {"proxies": {"http": url, "https": url}}


def cffi_request_proxies(proxy: dict | None) -> dict | None:
    """Native libcurl proxy dict supporting HTTP and SOCKS5 without spawning local relay threads."""
    if not proxy:
        return None
    parsed = urlsplit(proxy["server"])
    scheme = parsed.scheme if parsed.scheme in ("http", "socks5", "socks5h") else "http"
    auth = ""
    if proxy.get("username") or proxy.get("password"):
        auth = quote(proxy.get("username", ""), safe="") + ":" + quote(proxy.get("password", ""), safe="") + "@"
    url = f"{scheme}://{auth}{parsed.netloc}"
    return {"http": url, "https": url}


@contextmanager
def request_proxy_context(proxy: dict | None):
    """requests uses its native HTTP path or a short-lived local SOCKS adapter."""
    if proxy and urlsplit(proxy["server"]).scheme in ("socks5", "socks5h"):
        relay = HTTPProxyRelay(proxy)
        try:
            yield {"proxies": {"http": relay.url, "https": relay.url}}
        finally:
            relay.close()
    else:
        yield request_proxies(proxy)


def preflight_proxy(
    proxy: dict,
    target_host: str,
    target_port: int = 443,
    timeout: float = 6.0,
) -> tuple[bool, str]:
    """Verify HTTP or SOCKS5 proxy reachability, auth, and CONNECT to target_host:target_port.

    Returns (True, "") on success or (False, canonical_error_message) on failure.
    Never echoes proxy credentials.
    """
    sock: socket.socket | None = None
    try:
        parsed = urlsplit(normalize_server(proxy["server"]))
        host = parsed.hostname
        port = parsed.port
        scheme = parsed.scheme
        user = str(proxy.get("username") or "").encode("latin-1")
        pw = str(proxy.get("password") or "").encode("latin-1")
    except (ValueError, UnicodeError, KeyError, TypeError):
        return False, "VPN proxy unreachable, check address or switch proxy"
    if scheme in ("socks5", "socks5h") and (len(user) > 255 or len(pw) > 255):
        return False, "VPN proxy authentication failed (SOCKS5 credentials too long)"

    deadline = time.monotonic() + max(0.5, float(timeout))
    try:
        sock = socket.create_connection((host, port), timeout=max(0.5, deadline - time.monotonic()))

        def _rem() -> float:
            r = deadline - time.monotonic()
            if r <= 0:
                raise socket.timeout("preflight deadline exceeded")
            return r

        def _read_exact(n: int) -> bytes:
            buf = bytearray()
            while len(buf) < n:
                sock.settimeout(_rem())
                chunk = sock.recv(n - len(buf))
                if not chunk:
                    raise OSError("proxy closed connection")
                buf.extend(chunk)
            return bytes(buf)

        if scheme in ("socks5", "socks5h"):
            method = 2 if (user or pw) else 0
            sock.settimeout(_rem())
            sock.sendall(bytes((5, 1, method)))
            ver_rep = _read_exact(2)
            if ver_rep[0] != 5 or ver_rep[1] != method:
                return False, "VPN proxy authentication failed (SOCKS5 method rejected)"
            if method == 2:
                sock.settimeout(_rem())
                sock.sendall(bytes((1, len(user))) + user + bytes((len(pw),)) + pw)
                auth_rep = _read_exact(2)
                if auth_rep != bytes((1, 0)):
                    return False, "VPN proxy authentication failed (SOCKS5 credentials rejected)"
            try:
                addr = ipaddress.ip_address(target_host)
            except ValueError:
                dom = target_host.encode("idna")
                dest = bytes((3, len(dom))) + dom
            else:
                dest = bytes((1 if addr.version == 4 else 4,)) + addr.packed
            sock.settimeout(_rem())
            sock.sendall(bytes((5, 1, 0)) + dest + int(target_port).to_bytes(2, "big"))
            rep = _read_exact(4)
            if rep[0] != 5 or rep[1] != 0:
                return False, f"VPN proxy failed to connect to target (SOCKS5 error {rep[1]})"
            return True, ""

        req_lines = [
            f"CONNECT {target_host}:{target_port} HTTP/1.1",
            f"Host: {target_host}:{target_port}",
        ]
        if user or pw:
            auth_b64 = base64.b64encode(user + b":" + pw).decode("ascii")
            req_lines.append(f"Proxy-Authorization: Basic {auth_b64}")
        sock.settimeout(_rem())
        sock.sendall(("\r\n".join(req_lines) + "\r\n\r\n").encode("ascii"))
        head = bytearray()
        while b"\r\n" not in head and len(head) < 4096:
            sock.settimeout(_rem())
            chunk = sock.recv(512)
            if not chunk:
                break
            head.extend(chunk)
        first = bytes(head).split(b"\r\n", 1)[0].decode("latin-1", errors="replace").strip()
        parts = first.split(" ", 2)
        code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        if 200 <= code < 300:
            return True, ""
        if code == 407:
            return False, "VPN proxy authentication failed (HTTP 407)"
        if code > 0:
            return False, f"VPN proxy rejected connection (HTTP {code})"
        return False, "VPN proxy returned invalid response"
    except socket.timeout:
        return False, "VPN proxy timed out, change or remove proxy"
    except OSError:
        return False, "VPN proxy unreachable, check address or switch proxy"
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


class _RelayServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False

    def handle_error(self, request, client_address):
        # Socket errors must never print headers or credentials.
        pass


class _RelayHandler(socketserver.BaseRequestHandler):
    def handle(self):
        relay = self.server.relay
        client = self.request
        upstream = None
        connecting_upstream = False
        try:
            if not relay.track(client):
                return
            client.settimeout(15)
            # Read exactly through the header boundary: TLS bytes after CONNECT
            # must remain available for the bidirectional tunnel.
            head = bytearray()
            while not head.endswith(b"\r\n\r\n"):
                byte = client.recv(1)
                if not byte:
                    return
                head.extend(byte)
                if len(head) > 65536:
                    return
            lines = bytes(head[:-4]).split(b"\r\n")
            method, target, version = lines[0].split(b" ", 2)
            if method != b"CONNECT" and urlsplit(target.decode("ascii")).scheme != "http":
                return
            headers = [line for line in lines[1:]
                       if line.split(b":", 1)[0].lower() not in
                       (b"proxy-authorization", b"proxy-connection", b"connection")]
            if relay.scheme in ("socks5", "socks5h"):
                parsed = urlsplit(("//" if method == b"CONNECT" else "") + target.decode("ascii"))
                host = parsed.hostname
                port = parsed.port or (443 if method == b"CONNECT" else 80)
                if not host or parsed.username is not None or not 1 <= port <= 65535:
                    return
                connecting_upstream = True
                upstream = relay.connect_socks(host, port)
                connecting_upstream = False
                if not relay.track(upstream):
                    return
                if method == b"CONNECT":
                    client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                else:
                    path = parsed.path or "/"
                    if parsed.query:
                        path += "?" + parsed.query
                    request_line = b" ".join((method, path.encode("ascii"), version))
                    headers.append(b"Connection: close")
                    upstream.sendall(b"\r\n".join([request_line, *headers]) + b"\r\n\r\n")
            else:
                connecting_upstream = True
                upstream = socket.create_connection(relay.address, timeout=15)
                if not relay.track(upstream):
                    connecting_upstream = False
                    return
                if relay.authorization:
                    headers.append(b"Proxy-Authorization: " + relay.authorization)
                if method != b"CONNECT":
                    headers.append(b"Connection: close")
                upstream.sendall(b"\r\n".join([lines[0], *headers]) + b"\r\n\r\n")
                connecting_upstream = False
            client.settimeout(30)
            upstream.settimeout(30)
            while not relay.closed:
                readable, _, _ = select.select([client, upstream], [], [], 1)
                for source in readable:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is client else client).sendall(data)
        except (OSError, ValueError, UnicodeError):
            if connecting_upstream:
                relay.note_upstream_error()
            # A failed proxy must never trigger a direct connection.
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
        finally:
            for sock in (client, upstream):
                if sock:
                    relay.untrack(sock)
                    sock.close()


class HTTPProxyRelay:
    """Forward Chrome's requests to one authenticated HTTP proxy, never direct."""
    def __init__(self, proxy: dict):
        parsed = urlsplit(normalize_server(proxy["server"]))
        self.address = (parsed.hostname, parsed.port)
        self.scheme = parsed.scheme
        self.username = proxy.get("username", "").encode("latin-1")
        self.password = proxy.get("password", "").encode("latin-1")
        if self.scheme in ("socks5", "socks5h") and (len(self.username) > 255 or len(self.password) > 255):
            raise ValueError("SOCKS5 credentials must not exceed 255 bytes")
        self.authorization = None
        if proxy.get("username") or proxy.get("password"):
            credentials = (proxy.get("username", "") + ":" + proxy.get("password", "")).encode("latin-1")
            self.authorization = b"Basic " + base64.b64encode(credentials)
        self.closed = False
        self.upstream_errors = 0
        self._sockets = set()
        self._lock = threading.Lock()
        self.server = _RelayServer(("127.0.0.1", 0), _RelayHandler)
        self.server.relay = self
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    @staticmethod
    def _read_exact(sock, size):
        data = bytearray()
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise OSError("SOCKS5 proxy closed the connection")
            data.extend(chunk)
        return bytes(data)

    def connect_socks(self, host, port):
        sock = socket.create_connection(self.address, timeout=15)
        try:
            method = 2 if self.username or self.password else 0
            sock.sendall(bytes((5, 1, method)))
            if self._read_exact(sock, 2) != bytes((5, method)):
                raise OSError("SOCKS5 authentication method rejected")
            if method == 2:
                sock.sendall(bytes((1, len(self.username))) + self.username
                             + bytes((len(self.password),)) + self.password)
                if self._read_exact(sock, 2) != bytes((1, 0)):
                    raise OSError("SOCKS5 authentication failed")
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                domain = host.encode("idna")
                if not 1 <= len(domain) <= 255:
                    raise OSError("SOCKS5 hostname is invalid")
                destination = bytes((3, len(domain))) + domain
            else:
                destination = bytes((1 if address.version == 4 else 4,)) + address.packed
            sock.sendall(bytes((5, 1, 0)) + destination + int(port).to_bytes(2, "big"))
            reply = self._read_exact(sock, 4)
            if reply[:3] != bytes((5, 0, 0)):
                raise OSError("SOCKS5 connection rejected")
            length = {1: 4, 4: 16}.get(reply[3])
            if reply[3] == 3:
                length = self._read_exact(sock, 1)[0]
            if length is None:
                raise OSError("SOCKS5 response is invalid")
            self._read_exact(sock, length + 2)
            return sock
        except Exception:
            sock.close()
            raise

    def note_upstream_error(self):
        with self._lock:
            self.upstream_errors += 1

    def track(self, sock):
        with self._lock:
            if self.closed:
                sock.close()
                return False
            self._sockets.add(sock)
            return True

    def untrack(self, sock):
        with self._lock:
            self._sockets.discard(sock)

    def close(self):
        with self._lock:
            if self.closed:
                return
            self.closed = True
            for sock in self._sockets:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()
            self._sockets.clear()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
