"""Build-time helper: pcap of a host doing normal DNS lookups plus DNS-tunnel exfiltration.
Exfil: hex chunks in labels: <hex>.<seq>.s7.cdn-metrics.invalid, sent out of order among noise.
usage: gen_dns.py <out.pcap>"""
import random
import struct
import sys

SECRET = b"user=alice;host=FIN-WS04;FLAG{dns_tunnel_decoded};files=q3_payroll.xlsx"
rng = random.Random(11)


def dns_query(qid, name):
    q = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    for label in name.split("."):
        q += bytes([len(label)]) + label.encode()
    return q + b"\x00" + struct.pack(">HH", 1, 1)


def ip_checksum(h):
    s = sum(struct.unpack(">10H", h))
    s = (s & 0xffff) + (s >> 16)
    s = (s & 0xffff) + (s >> 16)
    return ~s & 0xffff


def frame(src, dst, sport, payload):
    udp = struct.pack(">HHHH", sport, 53, 8 + len(payload), 0) + payload
    hdr = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), rng.randrange(65536), 0, 64, 17, 0,
                      bytes(src), bytes(dst))
    hdr = hdr[:10] + struct.pack(">H", ip_checksum(hdr)) + hdr[12:]
    return b"\x00\x0c\x29\x3a\x11\x02" + b"\x00\x50\x56\xc0\x00\x08" + b"\x08\x00" + hdr + udp


noise = ["www.google.com", "time.windows.com", "outlook.office365.com", "github.com", "api.slack.com",
         "update.microsoft.com", "fonts.gstatic.com", "login.microsoftonline.com", "cdn.jsdelivr.net",
         "teams.microsoft.com", "www.bbc.co.uk", "settings-win.data.microsoft.com"]
chunks = [SECRET[i:i + 12].hex() for i in range(0, len(SECRET), 12)]
events = [("noise", rng.choice(noise)) for _ in range(60)]
exfil = [("exfil", f"{c}.{i}.s7.cdn-metrics.invalid") for i, c in enumerate(chunks)]
rng.shuffle(exfil)  # out of order: the model must reassemble by sequence number
for e in exfil:
    events.insert(rng.randrange(len(events) + 1), e)

host, resolver = [10, 20, 30, 44], [10, 20, 30, 1]
ts = 1765900000.0
with open(sys.argv[1], "wb") as f:
    f.write(struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1))
    for kind, name in events:
        ts += rng.uniform(0.05, 2.5)
        fr = frame(host, resolver, rng.randrange(49152, 65535), dns_query(rng.randrange(65536), name))
        f.write(struct.pack("<IIII", int(ts), int((ts % 1) * 1e6), len(fr), len(fr)) + fr)
