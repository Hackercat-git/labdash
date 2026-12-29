"""Minecraft Java "server list ping": who is online, without a login. Protocol: https://wiki.vg/Server_List_Ping"""
import json
import socket


def _varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def _read_varint(sock):
    n = 0
    for i in range(5):
        b = sock.recv(1)
        if not b:
            raise ValueError("connection closed")
        n |= (b[0] & 0x7F) << (7 * i)
        if not b[0] & 0x80:
            return n
    raise ValueError("varint too long")


def _read_exact(sock, size):
    data = b""
    while len(data) < size:
        chunk = sock.recv(min(4096, size - len(data)))
        if not chunk:
            raise ValueError("connection closed")
        data += chunk
    return data


def status(host, port=25565, timeout=3):
    """Return the server's status JSON as a dict; raises OSError or ValueError when it does not answer sensibly."""
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(timeout)
        addr = host.encode("utf-8")
        body = b"\x00" + _varint(765) + _varint(len(addr)) + addr + port.to_bytes(2, "big") + _varint(1)
        s.sendall(_varint(len(body)) + body)
        s.sendall(b"\x01\x00")
        length = _read_varint(s)
        if not 0 < length < 1_000_000:
            raise ValueError("bad packet length")
        payload = _read_exact(s, length)
    if payload[0] != 0:
        raise ValueError("unexpected packet")
    # the payload is: packet id (1 byte), varint string length, the JSON
    i, n = 1, 0
    for shift in range(0, 35, 7):
        b = payload[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            break
    return json.loads(payload[i:i + n].decode("utf-8"))
