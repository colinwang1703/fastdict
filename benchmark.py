"""Reproduce build and warm-cache timings. Uses no downloads during a run."""
import argparse
from pathlib import Path
import random
import statistics
import string
import tempfile
from time import perf_counter, perf_counter_ns

from fastdict import FastDict, build, read_words, _distance, _select_backend


def synthetic(n):
    rng = random.Random(112)
    # The numeric suffix guarantees uniqueness.
    for i in range(n):
        yield ''.join(rng.choices(string.ascii_lowercase, k=6)) + f'{i:06d}'


def typos(word, edits, rng):
    chars = list(word)
    for i in rng.sample(range(len(chars)), edits):
        chars[i] = 'x' if chars[i] != 'x' else 'z'
    return ''.join(chars)


def measure(func, queries, check):
    for q in queries[:min(100, len(queries))]:
        func(q)
    times = []
    for q in queries:
        t0 = perf_counter_ns()
        result = func(q)
        times.append((perf_counter_ns() - t0) / 1000)
        if not check(result):
            raise RuntimeError(f'no hit for {q}')
    p95 = statistics.quantiles(times, n=100, method='inclusive')[94]
    print(f'median {statistics.median(times):8.2f} us    p95 {p95:9.2f} us', flush=True)


def run(index, sample, count):
    rng = random.Random(1207)
    words = rng.choices(sample, k=count)
    q1 = [typos(w, 1, rng) for w in words]
    q2 = [typos(w, 2, rng) for w in words]
    print('distance engine:', _distance.__module__)
    with FastDict(index) as db:
        print(f'{len(db):,} keys / {index.stat().st_size / 2**20:.2f} MiB, {count} queries per test')
        print('exact       ', end='')
        measure(db.exact, words, bool)
        print('one edit    ', end='')
        measure(lambda q: db.find(q, 1, 5), q1, bool)
        if db.max_edits == 2:
            print('two edits   ', end='')
            measure(lambda q: db.find(q, 2, 5), q2, bool)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cmu', action='store_true', help='needs pip install cmudict')
    p.add_argument('--size', type=int, default=1_000_000)
    p.add_argument('--queries', type=int, default=2000)
    p.add_argument('--backend', choices=('auto', 'cpp', 'python'), default='auto')
    p.add_argument('-j', '--threads', type=int, default=0)
    p.add_argument('--repeat', type=int, default=1, help='number of timed builds')
    p.add_argument('--build-only', action='store_true', help='skip query timings')
    p.add_argument('--width', type=int, default=9)
    p.add_argument('-k', type=int, choices=(1, 2), default=2)
    cfg = p.parse_args()
    if cfg.size < 1 or cfg.repeat < 1 or (not cfg.build_only and cfg.queries < 2):
        p.error('size and repeat must be positive, queries must be at least 2')
    native, threads = _select_backend(cfg.backend, cfg.threads)
    print('build engine:', 'cpp' if native else 'python', 'workers:', threads)
    if cfg.cmu:
        import cmudict
        lines = sorted(set(cmudict.words()))
        sample = [w for w in lines if len(w) >= 2]
    else:
        pick = set(random.Random(82).sample(range(cfg.size), min(cfg.size, 20_000)))
        sample = []
        def stream():
            for i, w in enumerate(synthetic(cfg.size)):
                if i in pick:
                    sample.append(w)
                yield w
        lines = stream()
    with tempfile.TemporaryDirectory() as tmp:
        idx = Path(tmp) / 'words.idx'
        src = Path(tmp) / 'words.txt'
        with src.open('w', encoding='utf-8', newline='\n') as f:
            for word in lines:
                f.write(word + '\n')
        times = []
        for _ in range(cfg.repeat):
            idx.unlink(missing_ok=True)
            t0 = perf_counter()
            n = build(idx, read_words(src), width=cfg.width, max_edits=cfg.k,
                      backend=cfg.backend, threads=cfg.threads)
            times.append(perf_counter() - t0)
            print(f'build {n:,} keys in {times[-1]:.3f} s', flush=True)
        print(f'build median {statistics.median(times):.3f} s')
        if not cfg.build_only:
            run(idx, sample, cfg.queries)


if __name__ == '__main__':
    main()
