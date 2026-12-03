"""Keep Python code out of PowerShell native-command argument quoting."""
import argparse
import struct
import sys


def validate_runtime(version, pointer_bytes):
    if tuple(version[:2]) != (3, 11):
        raise ValueError("Python 3.11 is required.")
    if pointer_bytes != 8:
        raise ValueError("64-bit Python is required.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", action="store_true")
    args = parser.parse_args()
    try:
        validate_runtime(sys.version_info, struct.calcsize("P"))
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    if args.executable:
        print(sys.executable)
    else:
        print("Python 3.11 x64 check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
