"""Build and run the firmware's standalone host tests.

To add a test, add its path to host_tests.json under tests with any extra
sources and include directories (paths are relative to RLCD_CLOCK). If it
cannot run on a plain host, add it under skip with a specific reason instead.
On Windows, tests/host_stubs/mingw_posix_compat.h supplies the POSIX calls MinGW lacks.
"""
import argparse
import concurrent.futures
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'tests' / 'host_tests.json'
BUILD = ROOT / 'build_host_tests'


def run_test(item, shared, timeout):
    name, config = item
    output = BUILD / (Path(name).stem + ('.exe' if os.name == 'nt' else ''))
    includes = shared + config.get('includes', [])
    command = ['g++', '-std=c++17'] + [f'-I{ROOT / path}' for path in includes]
    if os.name == 'nt':
        command += ['-static', '-include', str(ROOT / 'tests/host_stubs/mingw_posix_compat.h')]
    command += [str(ROOT / name)] + [str(ROOT / path) for path in config.get('sources', [])]
    command += ['-o', str(output)]
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, errors='replace', timeout=120, creationflags=flags)
        if result.returncode:
            return name, 'FAIL', 'compile failed:\n' + result.stdout + result.stderr
        result = subprocess.run([str(output)], cwd=ROOT, capture_output=True, text=True, errors='replace', timeout=timeout, creationflags=flags)
        if result.returncode:
            return name, 'FAIL', f'exit {result.returncode}:\n' + result.stdout + result.stderr
        return name, 'PASS', ''
    except (OSError, subprocess.TimeoutExpired) as exc:
        return name, 'FAIL', str(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only', default='', help='run tests whose path contains this substring')
    parser.add_argument('--jobs', type=int, default=1, help='number of concurrent builds')
    parser.add_argument('--timeout', type=float, default=30, help='test timeout in seconds')
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('--jobs must be at least 1')
    if not 0 < args.timeout < float('inf'):
        parser.error('--timeout must be a positive finite number')
    if os.name == 'nt':
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    tests = manifest['tests']
    skips = manifest['skip']
    actual = {p.relative_to(ROOT).as_posix() for p in (ROOT / 'tests').rglob('*_host_test.cpp')}
    listed = set(tests) | set(skips)
    results = []
    for name in sorted(actual - listed):
        results.append((name, 'FAIL', 'missing from manifest'))
    for name in sorted(set(tests) & set(skips)):
        results.append((name, 'FAIL', 'listed in both tests and skip'))
    for name in sorted(listed - actual):
        if not (ROOT / name).is_file():
            results.append((name, 'FAIL', 'manifest file does not exist'))
    BUILD.mkdir(exist_ok=True)
    selected = [(name, config) for name, config in tests.items() if args.only in name]
    if args.only and not selected and not any(args.only in name for name in skips):
        parser.error(f'--only {args.only!r} matches no test')
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results.extend(pool.map(lambda item: run_test(item, manifest['includes'], args.timeout), selected))
    results.extend((name, 'SKIP', reason) for name, reason in skips.items() if args.only in name)
    counts = {'PASS': 0, 'SKIP': 0, 'FAIL': 0}
    for name, status, detail in sorted(results):
        counts[status] += 1
        print(f'{status} {name}' + (f': {" | ".join(detail.splitlines())}' if detail else ''), flush=True)
    print(f"Summary: {counts['PASS']} PASS, {counts['SKIP']} SKIP, {counts['FAIL']} FAIL")
    return int(counts['FAIL'] != 0)


if __name__ == '__main__':
    sys.exit(main())
