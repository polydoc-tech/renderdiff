import argparse
import sys
from importlib.metadata import version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="renderdiff",
        description="Compare two renders of the same PDFs, layer by layer.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('renderdiff')}")
    parser.parse_args(argv)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
