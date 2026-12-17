"""Run unittest groups in isolated processes on a single CI runner."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import subprocess
import sys


def run_group(modules: list[str]) -> subprocess.CompletedProcess:
    # Keep verbose output and tracebacks together, even for concurrent Qt tests.
    return subprocess.run(
        [sys.executable, "-m", "unittest", "-v", *modules],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", action="append", nargs="+", required=True, metavar="MODULE")
    groups = parser.parse_args().group
    failed = False
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = {pool.submit(run_group, group): group for group in groups}
        for task in as_completed(tasks):
            result = task.result()
            group = tasks[task]
            print(f"::group::{' '.join(group)}", flush=True)
            sys.stdout.buffer.write(result.stdout)
            print("\n::endgroup::", flush=True)
            if result.returncode:
                print(f"::error::Test group starting with {group[0]} exited with {result.returncode}")
                failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
