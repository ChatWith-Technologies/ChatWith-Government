"""Prepare an offline review queue beside a private connection index."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from graph.company_reviews import prepare

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    print("Prepared",prepare(parser.parse_args().folder),"comparisons")
