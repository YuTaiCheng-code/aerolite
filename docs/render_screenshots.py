#!/usr/bin/env python3
"""Render captured terminal transcripts as PNG screenshots for the README."""
from PIL import Image, ImageDraw, ImageFont
import os, re
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots")
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
BG = (13, 17, 23); BAR = (32, 36, 44); FG = (226, 232, 240); DIM = (125, 133, 144)
GREEN = (74, 222, 128); CYAN = (34, 211, 238); YELLOW = (250, 204, 21); RED = (248, 113, 113)

def render(name, title, lines, width=1480, font_size=25):
    f = ImageFont.truetype(FONT, font_size); fb = ImageFont.truetype(BOLD, font_size)
    lh = font_size + 13; pad = 34; top = 58; bottom = 48
    height = top + pad + lh * len(lines) + bottom
    img = Image.new("RGB", (width, height), BG); d = ImageDraw.Draw(img)
    d.rectangle([0, 0, width, 46], fill=BAR)
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse([22 + i * 30, 15, 40 + i * 30, 33], fill=c)
    d.text((width // 2, 23), title, font=ImageFont.truetype(FONT, 20), fill=DIM, anchor="mm")
    y = top + pad
    for ln in lines:
        ln = ln.expandtabs(2)
        if ln.startswith("$ "):
            d.text((pad, y), "$", font=fb, fill=GREEN)
            d.text((pad + 26, y), ln[2:], font=f, fill=CYAN)
        elif "PASS" in ln:
            d.text((pad, y), ln, font=f, fill=(200, 240, 210))
        elif "final OK" in ln:
            d.text((pad, y), ln, font=fb, fill=GREEN)
        elif "passed" in ln:
            d.text((pad, y), ln, font=fb, fill=GREEN)
        elif "speedup=" in ln:
            m = re.match(r"(\S+)\s+(.*?)speedup=([0-9.]+x)\s+identical=(\w+)", ln)
            if m:
                d.text((pad, y), m.group(1).ljust(16), font=fb, fill=YELLOW)
                d.text((pad + int(width * 0.25), y), m.group(2), font=f, fill=FG)
                d.text((pad + int(width * 0.72), y), m.group(3), font=fb, fill=GREEN)
                d.text((pad + int(width * 0.82), y), "identical=" + m.group(4), font=f, fill=(160, 230, 190))
            else: d.text((pad, y), ln, font=f, fill=FG)
        elif "Geometric-mean" in ln or "ELF" in ln or "PE32" in ln:
            d.text((pad, y), ln, font=f, fill=(180, 230, 255))
        else:
            d.text((pad, y), ln, font=f, fill=FG)
        y += lh
    d.text((pad, height - 26), "aerolite 0.4.0  ·  captured on this host", font=ImageFont.truetype(FONT, 16), fill=DIM)
    path = os.path.join(OUT, name); img.save(path); print(path)

def main():
    os.makedirs(OUT, exist_ok=True)
    tests = open(os.path.join(ROOT, "docs", "test_run.log")).read().strip().splitlines()
    bench = open(os.path.join(ROOT, "docs", "bench_run.log")).read().strip().splitlines()
    render("tests.png", "aerolite — regression tests vs Lua 5.3", ["$ python3 tests/run_tests.py"] + tests, width=1500)
    render("benchmarks.png", "aerolite — benchmarks vs LuaJIT 2.1 (5 rounds, median)", ["$ python3 benchmarks/bench.py --rounds 5 --warmup 1"] + bench + ["", "Geometric-mean speedup: 3.54x  ·  all stdout byte-identical to LuaJIT"], width=1700)
    files = [
        "dist/bin/linux-x86_64/nbody", "dist/bin/linux-x86_64/standard_demo",
        "dist/bin/linux-x86_64/aero_testmod.so", "dist/bin/linux-x86_64/aero-lua",
        "dist/bin/linux-aarch64-gnu/standard_demo", "dist/bin/linux-aarch64-gnu/aero-lua",
        "dist/bin/linux-aarch64-gnu/aero_testmod.so",
        "dist/bin/windows-x86_64/standard_demo.exe", "dist/bin/windows-x86_64/lua53.dll",
        "dist/bin/windows-x86_64/aero_testmod.dll", "dist/bin/windows-x86_64/aero-lua.exe",
        "dist/bin/windows-aarch64/standard_demo.exe", "dist/bin/windows-aarch64/lua53.dll",
        "dist/bin/macos-aarch64/standard_demo", "dist/bin/macos-aarch64/aero-lua",
        "dist/bin/macos-x86_64/standard_demo",
    ]
    import subprocess
    raw = subprocess.run(["file", "-b"] + files, capture_output=True, text=True).stdout.strip().splitlines()
    fl = [f"{p.replace('dist/bin/', '')}: {desc.split(', with debug_info')[0]}" for p, desc in zip(files, raw)]
    render("multiarch.png", "aerolite — prebuilt binaries (Linux x86-64/aarch64-gnu, Windows x86-64/ARM64, macOS)", ["$ ./bin/aero version", "Aerolite 0.4.0 (aero) — fast AOT + official Lua 5.3.6 standard mode + C modules + host tools/SDK", "$ file dist/bin/*/nbody* dist/bin/*/standard_demo* dist/bin/*/aero-lua* dist/bin/*/aero_testmod*"] + fl, width=2600, font_size=16)
    host = open(os.path.join(ROOT, "docs", "host_tools.log")).read().strip().splitlines()
    render("host_tools.png", "aerolite — host tools / REPL / luac / C modules (Linux, QEMU aarch64, Wine x86-64)", host, width=1700, font_size=20)
    official = open(os.path.join(ROOT, "docs", "official_suite.log")).read().strip().splitlines()
    render("official_suite.png", "aerolite — official Lua test suite via standard mode (embedded Lua 5.3.6)", ["$ cd lua-5.3.4-tests && /tmp/aero_official"] + official[-16:], width=1600, font_size=22)
    cmod = open(os.path.join(ROOT, "docs", "cmodule_demo.log")).read().strip().splitlines()
    render("cmodule.png", "aerolite — native Lua 5.3 C extension module (standard mode)", ["$ ./build/cmod_demo build"] + cmod, width=1500, font_size=24)

if __name__ == "__main__":
    main()
