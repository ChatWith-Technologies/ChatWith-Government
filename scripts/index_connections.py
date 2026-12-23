"""Build a private local index from the read-only records export."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from graph.explorer import import_snapshot, metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--data-dir", type=Path, default=Path.home() / ".chatwith-government")
    args = parser.parse_args()
    destination = args.data_dir / "connections.sqlite"
    if args.snapshot.resolve() == destination.resolve():
        parser.error("Use separate input and output files.")
    import_snapshot(destination, args.snapshot)
    print(json.dumps(metadata(destination), indent=2))


if __name__ == "__main__":
    main()
