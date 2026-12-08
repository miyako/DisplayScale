#!/usr/bin/env python3
"""Embed assets/logo.png as base64 in assets/logo.svg and install both in Resources."""
import argparse
import base64
import json
from pathlib import Path
import struct
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def validate_png(data):
    """Require the real square 8-bit artwork with intact chunk CRCs."""
    if data[:8] != PNG_SIGNATURE:
        raise ValueError("icon source is not a PNG file")
    if len(data) < 33:
        raise ValueError("icon source is a truncated PNG file")
    width, height, depth, color, compression, filtering, interlace = struct.unpack(
        ">IIBBBBB", data[16:29])
    if width != height or not 64 <= width <= 4096:
        raise ValueError("icon source must be a square PNG between 64 and 4096 pixels")
    if depth != 8 or interlace != 0 or compression != 0 or filtering != 0:
        raise ValueError("icon source must be an 8-bit non-interlaced PNG")
    if color not in (0, 2, 3, 4, 6):
        raise ValueError("icon source has an unsupported PNG color type")
    position = 8
    kinds = []
    while position < len(data):
        if position + 12 > len(data):
            raise ValueError("icon source has a truncated PNG chunk")
        length = struct.unpack(">I", data[position:position + 4])[0]
        kind = data[position + 4:position + 8]
        end = position + 8 + length
        if end + 4 > len(data):
            raise ValueError("icon source has a truncated PNG chunk")
        payload = data[position + 8:end]
        checksum = struct.unpack(">I", data[end:end + 4])[0]
        if checksum != zlib.crc32(kind + payload) & 0xffffffff:
            raise ValueError("icon source has a corrupt PNG chunk")
        kinds.append(kind)
        position = end + 4
    if kinds[:1] != [b"IHDR"] or kinds[-1:] != [b"IEND"] or b"IDAT" not in kinds[1:-1]:
        raise ValueError("icon source must contain IHDR, IDAT and IEND chunks")
    if color == 3 and b"PLTE" not in kinds:
        raise ValueError("icon source has a palette PNG without a PLTE chunk")


def generate(root, check=False):
    root = Path(root)
    config = json.loads((root / "template.json").read_text())
    assets = root / "assets"
    png = (assets / "logo.png").read_bytes()
    validate_png(png)
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="64" height="64" viewport-fill-opacity="0">\n'
           '  <image x="0" y="0" width="64" height="64" xlink:href="data:image/png;base64,'
           + base64.b64encode(png).decode("ascii") + '"/>\n</svg>\n').encode("ascii")
    targets = (
        (assets / "logo.svg", svg),
        (root / "component" / config["repository"] / "Resources" / "logo.png", png),
        (root / "component" / config["repository"] / "Resources" / "logo.svg", svg),
    )
    for path, content in targets:
        if check:
            if not path.is_file() or path.read_bytes() != content:
                raise ValueError("icon is missing or stale: " + str(path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        generate(args.root, args.check)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
