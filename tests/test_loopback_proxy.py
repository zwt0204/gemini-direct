import importlib.util
from pathlib import Path
import socket
import socketserver
import threading
import unittest

path = Path(__file__).resolve().parents[1] / 'scripts/loopback_proxy.py'
spec = importlib.util.spec_from_file_location('loopback_proxy', path)
proxy_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy_module)


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        while chunk := self.request.recv(2048):
            self.request.sendall(chunk)


class ProxyTests(unittest.TestCase):
    def test_binary_stream_and_half_close_are_preserved(self):
        with socketserver.ThreadingTCPServer(('127.0.0.1', 0), Echo) as upstream:
            upstream.daemon_threads = True
            worker = threading.Thread(target=upstream.serve_forever, daemon=True)
            worker.start()
            with proxy_module.LoopbackProxy(('127.0.0.1', 0), upstream.server_address) as proxy:
                forwarding = threading.Thread(target=proxy.serve_forever, daemon=True)
                forwarding.start()
                try:
                    payload = ('data: 中文 streaming\n\n' * 4096 + 'data: [DONE]\n\n').encode()
                    with socket.create_connection(proxy.server_address, timeout=5) as client:
                        client.sendall(payload)
                        client.shutdown(socket.SHUT_WR)
                        received = bytearray()
                        while chunk := client.recv(65536):
                            received.extend(chunk)
                    self.assertEqual(bytes(received), payload)
                finally:
                    proxy.shutdown()
                    forwarding.join(timeout=5)
                    upstream.shutdown()
                    worker.join(timeout=5)

    def test_non_loopback_endpoint_is_rejected_before_binding(self):
        for address, upstream in ((('0.0.0.0', 0), ('127.0.0.2', 4981)), (('127.0.0.1', 0), ('192.0.2.1', 4981))):
            with self.assertRaises(ValueError):
                proxy_module.LoopbackProxy(address, upstream)


if __name__ == '__main__':
    unittest.main()
