"""Answers "where is <MDNS_NAME>.local?" on the home network (multicast DNS).

python3-zeroconf 0.147 names the wrong record when it says "no IPv6 address",
which makes macOS wait 5 seconds on every lookup, so this small responder does
the one thing we need.
"""
import os
import re
import signal
import socket
import struct
import sys
import time

NAME = os.environ.get("MDNS_NAME", "").strip().lower().removesuffix(".local")
BIND = os.environ.get("BIND") or "0.0.0.0"
PORT = int(os.environ.get("PORT") or 8095)
GROUP = ("224.0.0.251", 5353)
A, NSEC, ANY, IN, FLUSH = 1, 47, 255, 1, 0x8000
TTL = 120
IP_MULTICAST_ALL = 49
HOST = b"".join(bytes([len(p)]) + p.encode() for p in (NAME, "local")) + b"\0"


def lan_ip():
    """The address other devices reach us on (connecting UDP sends nothing)."""
    if BIND != "0.0.0.0":
        return BIND
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return None  # network is not up yet


def record(kind, data, ttl=TTL, flush=FLUSH):
    return HOST + struct.pack(">HHIH", kind, IN | flush, ttl, len(data)) + data


def response(ip, wants_a, query_id=0, question=b"", ttl=TTL):
    """The address, or for any other type NSEC: "this name only has an A record"."""
    flush = 0 if question else FLUSH  # plain DNS clients do not know the flush bit
    body = (record(A, socket.inet_aton(ip), ttl, flush) if wants_a
            else record(NSEC, HOST + b"\x00\x01\x40", ttl, flush))
    return struct.pack(">6H", query_id, 0x8400, bool(question), 1, 0, 0) + question + body


def read_name(packet, pos):
    """Returns (lower-case labels, position after the name)."""
    labels, end = [], None
    for _ in range(64):  # limits pointer loops
        size = packet[pos]
        if size >= 0xC0:
            end = end or pos + 2
            pos = (size & 0x3F) << 8 | packet[pos + 1]
        elif size == 0:
            return labels, end or pos + 1
        else:
            labels.append(packet[pos + 1:pos + 1 + size].lower())
            pos += 1 + size
    raise ValueError("bad name")


def questions(packet):
    """Yields the record types asked about our name."""
    _, flags, count = struct.unpack_from(">3H", packet)
    if flags & 0x8000:  # someone else's answer
        return
    pos = 12
    for _ in range(count):
        labels, pos = read_name(packet, pos)
        kind, _ = struct.unpack_from(">HH", packet, pos)
        pos += 4
        if labels == [NAME.encode(), b"local"]:
            yield kind


def open_socket(ip):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # share the port with
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)  # the host's own Avahi
    s.bind(GROUP)
    s.setsockopt(socket.IPPROTO_IP, IP_MULTICAST_ALL, 0)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP[0]) + socket.inet_aton(ip))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
    s.settimeout(15)
    return s


def serve(s, ip):
    """Answers until our address changes."""
    s.sendto(response(ip, True), GROUP)
    while lan_ip() == ip:
        try:
            packet, sender = s.recvfrom(9000)
            for kind in set(questions(packet)):
                wants_a = kind in (A, ANY)
                if sender[1] == GROUP[1]:
                    s.sendto(response(ip, wants_a), GROUP)
                else:  # a simple DNS client: answer it directly, repeating its question
                    question = HOST + struct.pack(">HH", kind, IN)
                    s.sendto(response(ip, wants_a, struct.unpack_from(">H", packet)[0], question, 10), sender)
        except (TimeoutError, IndexError, ValueError, struct.error):
            pass  # nothing asked, or a malformed packet


def main():
    if not NAME or BIND.startswith("127."):
        return
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", NAME):
        sys.exit(f"MDNS_NAME '{NAME}' may only contain letters, digits and dashes")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while True:
        ip = lan_ip()
        try:
            if ip:
                with open_socket(ip) as s:
                    print(f"announcing http://{NAME}.local:{PORT} at {ip}")
                    try:
                        serve(s, ip)
                    finally:
                        s.sendto(response(ip, True, ttl=0), GROUP)  # goodbye
        except OSError as e:  # keep trying: the panel works without the name
            print("announce:", e)
        time.sleep(5)


main()
