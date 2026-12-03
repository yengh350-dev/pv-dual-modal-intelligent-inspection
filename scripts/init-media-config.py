"""Generate local-only media configuration with new keys, never overwrite it."""
import os
import argparse
import ipaddress
from pathlib import Path
import secrets

parser = argparse.ArgumentParser()
parser.add_argument("--lan-ip", help="Private IPv4 address of this deployment computer")
parser.add_argument("--allow-lan-http", action="store_true", help="Disable secure cookies for trusted LAN HTTP testing only")
args = parser.parse_args()
bind_ip = "127.0.0.1"
origin = "http://localhost:8080"
if args.lan_ip:
    address = ipaddress.IPv4Address(args.lan_ip)
    if not address.is_private or address.is_loopback or address.is_unspecified or address.is_link_local:
        parser.error("--lan-ip 必须为实际局域网网卡的私有 IPv4 地址")
    bind_ip = str(address)
    origin = ("http" if args.allow_lan_http else "https") + "://" + bind_ip + (":8080" if args.allow_lan_http else "")
elif args.allow_lan_http:
    parser.error("--allow-lan-http 仅能与 --lan-ip 一起使用")
target = Path(__file__).resolve().parents[1] / ".env.media"
content = ("JWT_SECRET=" + secrets.token_urlsafe(48) + "\n"
    "MEDIA_PUBLISH_TOKEN=" + secrets.token_urlsafe(32) + "\n"
    "MEDIA_AIRCRAFT=DJI Air 3S\nMEDIA_STREAM_NAME=air3-01\nMEDIA_BIND_IP=" + bind_ip + "\nMEDIA_RTMP_PORT=1935\n"
    "MEDIA_COOKIE_SECURE=" + ("false" if args.allow_lan_http else "true") + "\nALLOWED_ORIGINS=" + origin + "\n")
fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as file:
    file.write(content)
print("已生成私有配置 .env.media；RTMP 绑定 " + bind_ip + "，平台来源 " + origin + "。未显示密钥，未启动服务。")
