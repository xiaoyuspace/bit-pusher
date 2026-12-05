"""本地 SOCKS5 转发桥回环测试：伪造带账密认证的上游 SOCKS5，验证转发、认证失败与出口 IP 检测。

只连 127.0.0.1；沙箱内回环 connect 会被拦截，需用 BypassSandbox 运行。
"""
import socket
import struct
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from drivers.proxy_bridge import ProxyBridge, probe_exit_ip, recv_exact

USER, PASS = 'alice', 's3cret'
seen_targets = []


def fake_upstream(server):
    while True:
        try:
            conn, _ = server.accept()
        except OSError:
            return
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


def handle(conn):
    try:
        ver, n = recv_exact(conn, 2)
        methods = recv_exact(conn, n)
        assert 2 in methods
        conn.sendall(b'\x05\x02')
        _, ulen = recv_exact(conn, 2)
        user = recv_exact(conn, ulen).decode()
        plen = recv_exact(conn, 1)[0]
        pwd = recv_exact(conn, plen).decode()
        if (user, pwd) != (USER, PASS):
            conn.sendall(b'\x01\x01')
            return
        conn.sendall(b'\x01\x00')
        _, cmd, _, atyp = recv_exact(conn, 4)
        assert atyp == 3, '域名必须原样交给上游解析（避免本机 DNS 泄漏）'
        host = recv_exact(conn, recv_exact(conn, 1)[0]).decode()
        port = struct.unpack('>H', recv_exact(conn, 2))[0]
        seen_targets.append((host, port))
        conn.sendall(b'\x05\x00\x00\x01' + b'\x7f\x00\x00\x01' + b'\x00\x50')
        if host == 'api.ipify.org':
            recv = conn.recv(4096)
            assert recv.startswith(b'GET /?format=text HTTP/1.0')
            conn.sendall(b'HTTP/1.0 200 OK\r\nContent-Type: text/plain\r\n\r\n203.0.113.7')
            return
        while True:
            data = conn.recv(4096)
            if not data:
                return
            conn.sendall(data.upper())
    except Exception:
        pass
    finally:
        conn.close()


def socks_client(port, host, target_port=443):
    s = socket.create_connection(('127.0.0.1', port), timeout=5)
    s.sendall(b'\x05\x01\x00')
    assert recv_exact(s, 2) == b'\x05\x00'
    h = host.encode()
    s.sendall(b'\x05\x01\x00\x03' + bytes([len(h)]) + h + struct.pack('>H', target_port))
    head = recv_exact(s, 10)
    return s, head[1]


def main():
    upstream = socket.socket()
    upstream.bind(('127.0.0.1', 0))
    upstream.listen(16)
    up_port = upstream.getsockname()[1]
    threading.Thread(target=fake_upstream, args=(upstream,), daemon=True).start()

    bridge = ProxyBridge(('127.0.0.1', up_port, USER, PASS))
    bridge.start()
    s, code = socks_client(bridge.port, 'x.com')
    assert code == 0, code
    s.sendall(b'hello bridge')
    assert recv_exact(s, 12) == b'HELLO BRIDGE'
    s.close()
    assert ('x.com', 443) in seen_targets
    print('PASS 账密 SOCKS5 转发 + 远端 DNS')

    bad = ProxyBridge(('127.0.0.1', up_port, USER, 'wrong'))
    bad.start()
    s, code = socks_client(bad.port, 'x.com')
    assert code == 2, f'认证失败应返回 2，实际 {code}'
    s.close()
    bad.stop()
    print('PASS 上游认证失败时拒绝连接（不回退直连）')

    port = bridge.port
    bridge.stop()
    revived = ProxyBridge(('127.0.0.1', up_port, USER, PASS), port=port)
    revived.start()
    assert revived.port == port
    s, code = socks_client(port, 'www.bilibili.com')
    assert code == 0
    s.close()
    revived.stop()
    print('PASS 服务重启后可在原端口恢复转发桥')

    assert probe_exit_ip(('127.0.0.1', up_port, USER, PASS)) == '203.0.113.7'
    print('PASS 出口 IP 检测')
    upstream.close()
    print('BRIDGE_TESTS_PASSED')


if __name__ == '__main__':
    main()
