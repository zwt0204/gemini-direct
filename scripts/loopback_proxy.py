#!/usr/bin/env python3
"""Forward an optional Docker loopback alias without inspecting request data."""
import argparse
import ipaddress
import socket
import socketserver
import threading


def relay(source, destination):
    try:
        while chunk := source.recv(65536):
            destination.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            destination.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            upstream = socket.create_connection(self.server.upstream_address, timeout=15)
        except OSError:
            return
        with upstream:
            upstream.settimeout(None)
            sender = threading.Thread(target=relay, args=(self.request, upstream), daemon=True)
            sender.start()
            relay(upstream, self.request)
            try:
                upstream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sender.join(timeout=1)


class LoopbackProxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, upstream_address):
        for host, port in (address, upstream_address):
            if not ipaddress.ip_address(host).is_loopback or not 0 <= port <= 65535:
                raise ValueError('Proxy endpoints must be local loopback addresses and valid ports.')
        self.upstream_address = upstream_address
        super().__init__(address, Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--listen-port', type=int, default=4981)
    parser.add_argument('--upstream-port', type=int, default=4981)
    args = parser.parse_args()
    with LoopbackProxy(('127.0.0.1', args.listen_port), ('127.0.0.2', args.upstream_port)) as proxy:
        print(f'Forwarding 127.0.0.1:{proxy.server_address[1]} to 127.0.0.2:{args.upstream_port}', flush=True)
        try:
            proxy.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
