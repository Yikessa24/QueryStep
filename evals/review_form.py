"""Make an offline, self-contained form from an unmarked blind review packet."""

import argparse
from base64 import b64encode
from importlib.resources import files
import json
from pathlib import Path

from evals.review import GUIDE, RUBRIC, VERSION, _validate, load


def render(key, packet):
    role = packet.get("role")
    if role not in ("A", "B", "C") or packet.get("instructions") != GUIDE:
        raise ValueError("Expected a blind reviewer or adjudication packet.")
    if (packet.get("reviewer") is not None or not packet.get("items")
            or any(item["note"] is not None or any(x is not None for x in item["ratings"].values())
                   for item in packet["items"])):
        raise ValueError("Generate a new form only from an unmarked, nonempty packet.")
    # A and B get every selected response. C sees only the disputed subset.
    indices = (set(range(len(key["trials"]))) if role != "C" else
               {key["map"][role].get(item["id"]) for item in packet["items"]})
    if None in indices:
        raise ValueError("Unregistered review item.")
    _validate(key, {**packet, "reviewer": "preflight"}, role, indices)
    # The key and any extra top-level fields stay outside the distributable HTML.
    # Keep the body as JSON text. Re-serializing in JS would turn e.g. 1.0 into
    # 1 and invalidate Python's digest check on an otherwise untouched packet.
    data = {"version": VERSION, "packet": packet["packet"], "role": role, "criteria": RUBRIC,
            "instructions": GUIDE, "items": []}
    for item in packet["items"]:
        body = {k: item[k] for k in ("input", "response", "learner_tier")}
        data["items"].append({"id": item["id"], "body": json.dumps(
            body, ensure_ascii=False, allow_nan=False, separators=(",", ":"))})
    encoded = b64encode(json.dumps(data, ensure_ascii=False, allow_nan=False).encode()).decode("ascii")
    template = files("evals").joinpath("review_form.html").read_text(encoding="utf-8")
    return template.replace("__BLIND_PACKET_BASE64__", encoded)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("key", "packet", "output"):
        cli.add_argument("--"+arg, type=Path, required=True)
    opts = cli.parse_args()
    html = render(load(opts.key), load(opts.packet))
    with opts.output.open("x", encoding="utf-8") as handle:
        handle.write(html)


if __name__ == "__main__":
    main()
