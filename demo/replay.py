"""Create an offline acceptance replay from a local verification.json, without paths or host data."""
import argparse
from pathlib import Path
import hashlib
import json
from PIL import Image, ImageDraw, ImageFont


def read(path):
    doc = json.loads(path.read_bytes())
    if doc["solver_started"] is not False or doc["profile"] not in {"toolkit", "compat"}:
        raise ValueError("an offline MCP receipt is required")
    files = sorted(Path(__file__).with_name("cases").glob("*.json"))
    if len(files) != 6 or len(doc["results"]) != len(files):
        raise ValueError("incomplete demo")
    for item, file in zip(doc["results"], files):
        if file.name != item["case"] or hashlib.sha256(file.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("fixture mismatch")
    channel, pipe, heat, traverse, decay, missing = (item["values"] for item in doc["results"])
    return doc["profile"], [
        ("Channel", f"p = {channel['gci.apparent_order_p']:.2f}    U = {channel['gci.phi_ext_21']:.3f} m/s", "FVM"),
        ("Pipe", f"Re = {pipe['reynolds']:g}    dP = {pipe['reference.dp_Pa']:g} Pa", "LAMINAR"),
        ("Wall", f"Q = {heat['reference.power_W']:g} W    balance = {heat['checks.energy.value']:g}", heat["overall"]),
        ("Duct traverse", f"{traverse['reference.point_mean_m_s']:.1f} vs {traverse['reference.area_mean_m_s']:.1f} m/s", "WEIGHTING"),
        ("Transient", f"abs. error = {decay['reference.abs_error']:.5f}", decay["overall"]),
        ("Missing data", missing["recommended_next_action"], missing["overall"]),
    ]


def frames(server, rows):
    title = ImageFont.truetype("segoeuib.ttf", 37)
    label = ImageFont.truetype("segoeuib.ttf", 21)
    code = ImageFont.truetype("consola.ttf", 21)
    pale, teal, amber, white = "#a7bbd4", "#64e2c2", "#ffd088", "#f5f9ff"
    for n in range(1, 7):
        img = Image.new("RGB", (1024, 528), "#0d1a30")
        d = ImageDraw.Draw(img)
        d.text((42, 22), "OMP   /   FLUENT MCP                                      OFFLINE   +   STDIO", teal, code)
        d.text((40, 62), "Six checks before a live solve", white, title)
        d.text((42, 122), f"> python demo/verify.py --server {server} --record", pale, code)
        for i, (name, value, state) in enumerate(rows[:n]):
            y = 171 + i*47
            d.line((42, y-6, 982, y-6), "#293952")
            d.text((42, y), f"{i+1:02d}", pale, code)
            d.text((110, y-3), name, white, label)
            d.text((345, y), value, white, code)
            d.text((812, y), state, amber if state == "UNKNOWN" else teal, code)
        d.rectangle((42, 458, 42+940*n//6, 461), fill=teal)
        d.text((42, 478), "UNKNOWN is expected for inapplicable or incomplete evidence." if n == 6
               else "Numerical references and synthetic telemetry   /   No Fluent session", pale, code)
        yield img


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("gif", type=Path)
    parser.add_argument("--frames", type=Path)
    args = parser.parse_args()
    images = list(frames(*read(args.receipt)))
    args.gif.parent.mkdir(exist_ok=True, parents=True)
    images[0].save(args.gif, save_all=True, append_images=images[1:], duration=[950]*5+[5500], loop=0)
    if args.frames:
        args.frames.mkdir(exist_ok=True, parents=True)
        for i, frame in enumerate(images):
            frame.save(args.frames / f"{i}.png")
