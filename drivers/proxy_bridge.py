"""本地 SOCKS5 转发桥。

Chrome 不支持带账号密码的 SOCKS5 代理。本模块在 127.0.0.1 的随机端口提供无认证 SOCKS5 入口，
由转发桥代为完成上游 SOCKS5 用户名/密码认证（RFC 1928 / RFC 1929）并透明转发流量。
域名原样交给上游代理解析，避免本机 DNS 泄漏；上游不可用时直接失败，不会回退直连。
"""
import ipaddress
import select
import socket
import struct
import threading


class ProxyError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def recv_exact(sock, size):
    data = b''
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ProxyError('连接被提前关闭')
        data += chunk
    return data


def read_address(sock, atyp):
    if atyp == 1:
        raw = recv_exact(sock, 4)
    elif atyp == 3:
        length = recv_exact(sock, 1)
        raw = length + recv_exact(sock, length[0])
    elif atyp == 4:
        raw = recv_exact(sock, 16)
    else:
        raise ProxyError('不支持的地址类型', 8)
    return raw, recv_exact(sock, 2)


def encode_domain(host):
    data = host.encode('idna')
    if not 0 < len(data) <= 255:
        raise ProxyError('目标域名长度无效')
    return bytes([len(data)]) + data


def connect_upstream(upstream, atyp, address, port_bytes, timeout=20):
    """通过上游 SOCKS5（可带账密）建立到目标地址的隧道，返回已就绪的套接字。"""
    host, port, username, password = upstream
    sock = socket.create_connection((host, int(port)), timeout=timeout)
    try:
        sock.sendall(b'\x05\x01\x02' if username else b'\x05\x01\x00')
        version, method = recv_exact(sock, 2)
        if version != 5:
            raise ProxyError('上游不是 SOCKS5 代理')
        if method == 2:
            user = username.encode('utf-8')
            pwd = (password or '').encode('utf-8')
            if not 0 < len(user) <= 255 or len(pwd) > 255:
                raise ProxyError('代理账号或密码过长')
            sock.sendall(b'\x01' + bytes([len(user)]) + user + bytes([len(pwd)]) + pwd)
            _, status = recv_exact(sock, 2)
            if status != 0:
                raise ProxyError('上游代理账号或密码错误', 2)
        elif method != 0:
            raise ProxyError('上游代理不接受可用的认证方式', 2)
        sock.sendall(b'\x05\x01\x00' + bytes([atyp]) + address + port_bytes)
        head = recv_exact(sock, 4)
        if head[0] != 5:
            raise ProxyError('上游代理响应异常')
        if head[1] != 0:
            raise ProxyError(f'上游代理拒绝连接（代码 {head[1]}）', head[1] if 0 < head[1] <= 8 else 1)
        read_address(sock, head[3])
        sock.settimeout(None)
        return sock
    except Exception:
        sock.close()
        raise


def reply(code):
    return b'\x05' + bytes([code]) + b'\x00\x01' + b'\x00' * 6


class ProxyBridge:
    def __init__(self, upstream, port=0):
        self.upstream = upstream
        self.requested_port = int(port or 0)
        self.port = None
        self._server = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._sockets = set()

    @property
    def running(self):
        return self._server is not None and not self._stop.is_set()

    def start(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            server.bind(('127.0.0.1', self.requested_port))
            server.listen(128)
        except OSError:
            server.close()
            raise
        server.settimeout(0.5)
        self._server = server
        self.port = server.getsockname()[1]
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self.port

    def stop(self):
        self._stop.set()
        if self._server:
            try:
                self._server.close()
            except OSError:
                pass
        with self._lock:
            sockets = list(self._sockets)
            self._sockets.clear()
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass

    def _track(self, sock):
        with self._lock:
            self._sockets.add(sock)

    def _untrack(self, sock):
        with self._lock:
            self._sockets.discard(sock)
        try:
            sock.close()
        except OSError:
            pass

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                client, address = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if address[0] != '127.0.0.1':
                client.close()
                continue
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client):
        upstream = None
        self._track(client)
        try:
            client.settimeout(30)
            version, count = recv_exact(client, 2)
            if version != 5:
                return
            methods = recv_exact(client, count)
            if 0 not in methods:
                client.sendall(b'\x05\xff')
                return
            client.sendall(b'\x05\x00')
            version, command, _, atyp = recv_exact(client, 4)
            address, port_bytes = read_address(client, atyp)
            if version != 5 or command != 1:
                client.sendall(reply(7))
                return
            try:
                upstream = connect_upstream(self.upstream, atyp, address, port_bytes)
            except ProxyError as exc:
                client.sendall(reply(exc.code))
                return
            except OSError:
                client.sendall(reply(1))
                return
            self._track(upstream)
            client.sendall(reply(0))
            client.settimeout(None)
            self._relay(client, upstream)
        except (OSError, ProxyError, ValueError):
            pass
        finally:
            if upstream is not None:
                self._untrack(upstream)
            self._untrack(client)

    def _relay(self, left, right):
        pair = [left, right]
        while not self._stop.is_set():
            readable, _, broken = select.select(pair, [], pair, 1.0)
            if broken:
                return
            for sock in readable:
                data = sock.recv(65536)
                if not data:
                    return
                (right if sock is left else left).sendall(data)


def probe_exit_ip(upstream, timeout=15):
    """经上游代理访问 api.ipify.org，返回代理出口 IP，用于核对 IP 隔离是否生效。"""
    host = 'api.ipify.org'
    sock = connect_upstream(upstream, 3, encode_domain(host), struct.pack('>H', 80), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b'GET /?format=text HTTP/1.0\r\nHost: api.ipify.org\r\nUser-Agent: curl/8.5\r\n\r\n')
        data = b''
        while len(data) < 65536:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    finally:
        sock.close()
    head, _, body = data.partition(b'\r\n\r\n')
    if b' 200 ' not in head.split(b'\r\n', 1)[0]:
        raise ProxyError('出口 IP 检测服务返回异常')
    text = body.decode('ascii', 'replace').strip()
    return str(ipaddress.ip_address(text))
