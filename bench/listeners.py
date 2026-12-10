#!/usr/bin/env python3
"""Open a known set of TCP ports so every scanner has the same ground truth."""

import selectors, socket, sys

PORTS = [
    22,
    80,
    443,
    631,
    1883,
    3000,
    3306,
    5432,
    6379,
    8000,
    8080,
    8443,
    9000,
    9090,
    9200,
]
sel = selectors.DefaultSelector()
for p in PORTS:
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", p))
    s.listen(128)
    s.setblocking(False)
    sel.register(s, selectors.EVENT_READ)
print("listening on", PORTS, flush=True)
while True:
    for key, _ in sel.select():
        c, _ = key.fileobj.accept()
        c.close()
