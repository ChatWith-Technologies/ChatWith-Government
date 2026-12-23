"""Install the pinned CPU reader separately from the offline case desk."""

import argparse
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.evidence_reader import FILES, MODEL, REVISION, score, verified


def install(target):
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        for name, checksum in FILES.items():
            path = target / Path(name).name
            if path.is_file() and verified(path, checksum):
                continue
            part = Path(tmp) / path.name
            with (
                urllib.request.urlopen(
                    f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}",
                    timeout=90,
                ) as src,
                part.open("wb") as out,
            ):
                shutil.copyfileobj(src, out)
            if not verified(part, checksum):
                raise ValueError("Unexpected reader file")
            part.replace(path)
    if (
        score(target, [("The hearing took place.", "The hearing was cancelled.")])[0][0]
        < 0.9
    ):
        raise ValueError("Local model check failed")
    print("Verified offline reader", MODEL, REVISION)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    install(parser.parse_args().workspace.resolve() / "evidence-reader")
