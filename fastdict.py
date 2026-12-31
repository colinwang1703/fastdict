#!/usr/bin/env python3
"""静态字符串词典。Python 3.10+，仅用标准库即可运行。

  python fastdict.py build words.txt words.idx
  python fastdict.py query words.idx chemsitry -k 1
  python fastdict.py query words.idx                     # 逐行输入，复用索引

每行 key 或 key<TAB>value。默认 UTF-8，其他编码可用 --encoding 指定。
--skip-invalid 跳过无法解码的整行，并在结束时报告数量。
默认区分大小写，--fold 可忽略大小写。
可选加速：python -m pip install numpy rapidfuzz
"""
from __future__ import annotations

import argparse
import codecs
import heapq
import io
import json
import mmap
import os
import shutil
import struct
import sys
import tempfile
import unicodedata
from array import array
from bisect import bisect_left
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from typing import Callable, Iterable, NamedTuple
from zlib import crc32


class Hit(NamedTuple):
    key: str
    value: str | None
    distance: int


def _osa(a: str, b: str, *, score_cutoff: int) -> int:
    """Banded optimal string alignment. Values above the cutoff are equivalent."""
    k = score_cutoff
    if abs(len(a) - len(b)) > k:
        return k + 1
    if a == b:
        return 0
    if k == 0:
        return 1
    inf = k + 1
    prev = {j: j for j in range(min(len(b), k) + 1)}
    older = {}
    for i, ch in enumerate(a, 1):
        row = {0: i} if i <= k else {}
        for j in range(max(1, i - k), min(len(b), i + k) + 1):
            d = min(prev.get(j, inf) + 1, row.get(j - 1, inf) + 1,
                    prev.get(j - 1, inf) + (ch != b[j - 1]))
            if (i >= 2 and j >= 2 and ch == b[j - 2] and a[i - 2] == b[j - 1]):
                d = min(d, older.get(j - 2, inf) + 1)
            row[j] = d
        if min(row.values()) > k:
            return inf
        older, prev = prev, row
    return min(inf, prev[len(b)])


try:
    from rapidfuzz.distance.OSA import distance as _distance
except ImportError:
    _distance = _osa

# Layout: header, [key byte length + key + optional TAB/value] records,
# N+1 offsets, sorted uint64 postings, bucket directory. All integers little-endian.
_MAGIC = b'FDICT01\0'
_HEADER = struct.Struct('<8sBBBBQQQQ')
_SIZE = struct.Struct('<I')
_SHARD_BITS = 7
_SHARDS = 1 << _SHARD_BITS
_MASK = 0xFFFFFFFC
_ID = 0xFFFFFFFF


def _check_platform():
    if sys.byteorder != 'little' or sys.maxsize <= _ID or array('Q').itemsize != 8:
        raise RuntimeError('请使用 64 位小端 Python')


def _norm(s, fold):
    return unicodedata.normalize('NFC', s.casefold()) if fold else s


def _deletions(word, width, k):
    """Yield (subsequence, deletion count), keeping both ends of long keys.

    One edit affects at most one retained character on each side of a
    common subsequence: a boundary shift evicts at most one character
    and adds at most one. Thus after <= k edits the two sketches still
    share a subsequence obtained by <= k deletions from EACH sketch.
    Hash collisions can add candidates, never remove them.
    """
    if len(word) > width:
        word = word[:(width + 1) // 2] + word[-(width // 2):]
    yield word, 0
    for i, c in enumerate(word):
        if i and c == word[i - 1]:
            continue
        one = word[:i] + word[i + 1:]
        yield one, 1
        if k == 2:
            for j in range(i, len(one)):
                if j == i or one[j] != one[j - 1]:
                    yield one[:j] + one[j + 1:], 2


def _pack_postings(tmp, output, count, progress=None):
    """Partition by high hash bits, sorting just one shard at a time."""
    if progress is not None and count:
        progress('pack', 0, count)
    np = None
    if count >= 250_000:
        try:
            import numpy as np
        except ImportError:
            pass
    # A directory lookup usually leaves about 8..16 postings to binary-search.
    bits = min(30, max(_SHARD_BITS, count.bit_length() - 4))
    shift = 64 - bits
    per_shard = 1 << (bits - _SHARD_BITS)
    base = 0
    with (tmp / 'directory').open('wb') as directory:
        for shard in range(_SHARDS):
            part = tmp / str(shard)
            if not part.exists():
                (array('Q', [base]) * per_shard).tofile(directory)
                continue
            first = shard * per_shard
            if np is not None:
                rows = np.fromfile(part, dtype=np.uint64)
                rows.sort()
                starts = np.arange(first, first + per_shard, dtype=np.uint64) << shift
                offsets = rows.searchsorted(starts).astype(np.uint64) + base
                directory.write(offsets)
                output.write(rows)
                base += len(rows)
                del rows
            else:
                rows = array('Q')
                with part.open('rb') as f:
                    rows.fromfile(f, part.stat().st_size // 8)
                rows = array('Q', sorted(rows))
                offsets = array('Q', (base + bisect_left(rows, n << shift)
                                      for n in range(first, first + per_shard)))
                offsets.tofile(directory)
                rows.tofile(output)
                base += len(rows)
                del rows
            part.unlink()
            if progress is not None and base < count:
                progress('pack', base, count)
        directory.write(struct.pack('<Q', base))
    if base != count:
        raise OSError('索引写入不完整')
    with (tmp / 'directory').open('rb') as f:
        shutil.copyfileobj(f, output)
    if progress is not None:
        progress('pack', count, count)
    return bits


def build(path: str | Path, lines: Iterable[str], *, max_edits: int = 2,
          width: int = 9, fold: bool = False, replace: bool = False,
          skip_invalid: bool = False,
          progress: Callable[[str, int, int | None], None] | None = None) -> int:
    """Return indexed row count. Optional callback receives ('index', rows, None)
    and ('pack', postings_written, total_postings). No pre-scan is needed.
    skip_invalid skips Python strings that cannot be encoded as UTF-8.
    For source decoding errors use read_words(..., skip_invalid=True).
    """
    _check_platform()
    if (not isinstance(max_edits, int) or max_edits not in (1, 2) or
            not isinstance(width, int) or not 3 <= width <= 64):
        raise ValueError('max_edits 为 1 或 2，width 为 3 到 64')
    if isinstance(lines, (str, bytes)):
        raise TypeError('请传入键的迭代器或已打开的文本文件')
    dest = Path(path)
    if dest.exists() and not replace:
        raise FileExistsError(f'{path} 已存在。确认重建时请指定 --replace')
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix='.fd-') as d:
        tmp = Path(d)
        shards = [array('Q') for _ in range(_SHARDS)]

        def flush(i, buf):
            with (tmp / str(i)).open('ab') as part:
                buf.tofile(part)
            del buf[:]

        n = total = 0
        with (tmp / 'index').open('wb') as out, (tmp / 'offsets').open('wb') as offsets:
            out.write(bytes(_HEADER.size))
            pos = _HEADER.size
            if progress is not None:
                progress('index', 0, None)
            for line_no, line in enumerate(lines, 1):
                if progress is not None and line_no % 1024 == 0:
                    progress('index', n, None)
                line = line.rstrip('\r\n')
                if not line:
                    continue
                try:
                    raw = line.encode()
                except UnicodeEncodeError:
                    if skip_invalid:
                        continue
                    raise
                key = line.partition('\t')[0]
                if not key:
                    raise ValueError(f'第 {line_no} 行的键为空')
                if n > _ID:
                    raise OverflowError('单个索引最多支持 2**32 条记录')
                offsets.write(struct.pack('<Q', pos))
                out.write(_SIZE.pack(len(key.encode())))
                out.write(raw)
                pos += 4 + len(raw)
                word = _norm(key, fold)
                # High 30 bits: hash. Next 2: deletion count (3 = exact).
                # Low 32 bits: row ID. An exact lookup never walks a fuzzy bucket.
                codes = {(crc32(s.encode()) & _MASK) | e
                         for s, e in _deletions(word, width, max_edits)}
                codes.add((crc32(word.encode()) & _MASK) | 3)
                for code in codes:
                    i = code >> (32 - _SHARD_BITS)
                    buf = shards[i]
                    buf.append((code << 32) | n)
                    if len(buf) >= 8192:
                        flush(i, buf)
                total += len(codes)
                n += 1
            offsets.write(struct.pack('<Q', pos))
            offsets.close()
            for i, buf in enumerate(shards):
                if buf:
                    flush(i, buf)
            with (tmp / 'offsets').open('rb') as offsets_in:
                shutil.copyfileobj(offsets_in, out)
            if progress is not None:
                progress('index', n, None)
            bits = _pack_postings(tmp, out, total, progress)
            size = out.tell()
            out.seek(0)
            out.write(_HEADER.pack(_MAGIC, max_edits, width, int(fold), bits,
                                   n, pos, total, size))
        ready = tmp / 'index'
        if replace:
            os.replace(ready, dest)
        else:
            # Atomic no-overwrite publish, even with two concurrent builders.
            os.link(ready, dest)
    return n


class FastDict:
    """Memory-mapped, read-only index. Reuse a single instance for many queries."""

    def __init__(self, path: str | Path):
        _check_platform()
        with open(path, 'rb') as f:
            h = f.read(_HEADER.size)
            if len(h) != _HEADER.size:
                raise ValueError('不是完整的 FastDict 索引')
            magic, k, width, fold, bits, n, pos, total, size = _HEADER.unpack(h)
            start = pos + (n + 1) * 8
            end = start + total * 8
            if (magic != _MAGIC or not _SHARD_BITS <= bits <= 30 or
                    k not in (1, 2) or not 3 <= width <= 64 or fold > 1 or
                    n > 1 << 32 or pos < _HEADER.size or
                    size != os.fstat(f.fileno()).st_size or size != end + ((1 << bits) + 1) * 8):
                raise ValueError('索引版本不符或文件损坏')
            self._mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        view = memoryview(self._mm)
        self._offsets = view[pos:start].cast('Q')
        self._rows = view[start:end].cast('Q')
        self._buckets = view[end:].cast('Q')
        self._shift = 32 - bits
        self.max_edits, self.width, self.fold, self._n = k, width, bool(fold), n

    def __len__(self):
        return self._n

    def close(self):
        if not self._mm.closed:
            self._offsets.release()
            self._rows.release()
            self._buckets.release()
            self._mm.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _ids(self, code, span=0):
        index = code >> self._shift
        hi = self._buckets[index + 1]
        rows = self._rows
        lo = bisect_left(rows, code << 32, self._buckets[index], hi)
        stop = (code + span + 1) << 32
        for i in range(lo, hi):
            entry = rows[i]
            if entry >= stop:
                break
            yield entry & _ID

    def _key(self, row):
        p = self._offsets[row]
        size = _SIZE.unpack_from(self._mm, p)[0]
        return self._mm[p + 4:p + 4 + size].decode()

    def _hit(self, distance, row):
        p = self._offsets[row]
        size = _SIZE.unpack_from(self._mm, p)[0]
        sep = p + 4 + size
        end = self._offsets[row + 1]
        value = self._mm[sep + 1:end].decode() if sep < end else None
        return Hit(self._mm[p + 4:sep].decode(), value, distance)

    def exact(self, query: str) -> Hit | None:
        """First exact hit, respecting the index's case setting."""
        q = _norm(query, self.fold)
        for row in self._ids((crc32(q.encode()) & _MASK) | 3):
            if _norm(self._key(row), self.fold) == q:
                return self._hit(0, row)
        return None

    def _at_distance(self, q, radius):
        seen = set()
        for s, _ in _deletions(q, self.width, radius):
            code = crc32(s.encode()) & _MASK
            for row in self._ids(code, radius):
                if row in seen:
                    continue
                seen.add(row)
                word = _norm(self._key(row), self.fold)
                if abs(len(q) - len(word)) <= radius:
                    d = _distance(q, word, score_cutoff=radius)
                    if d == radius:
                        yield row

    def find(self, query: str, max_edits: int | None = None, limit: int = 10) -> list[Hit]:
        """Best hits sorted by OSA distance, then input order. No candidate cap."""
        k = self.max_edits if max_edits is None else max_edits
        if not isinstance(k, int) or not 0 <= k <= self.max_edits:
            raise ValueError(f'max_edits 必须在 0 到 {self.max_edits} 之间')
        if not isinstance(limit, int) or limit <= 0:
            raise ValueError('limit 必须是正整数')
        q = _norm(query, self.fold)
        hits = []
        for row in self._ids((crc32(q.encode()) & _MASK) | 3):
            if _norm(self._key(row), self.fold) == q:
                hits.append(self._hit(0, row))
                if len(hits) == limit:
                    return hits
        for radius in range(1, k + 1):
            # Stop before the more expensive second pass if the first one suffices.
            best = heapq.nsmallest(limit - len(hits), self._at_distance(q, radius))
            hits.extend(self._hit(radius, row) for row in best)
            if len(hits) == limit:
                break
        return hits


def _input_encoding(name, prefix=b''):
    """Detect Unicode BOMs. Never guess a legacy code page from a few bytes."""
    if name is None:
        if prefix.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            return 'utf-32'
        if prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return 'utf-16'
        return 'utf-8-sig'
    try:
        codec = codecs.lookup(name)
        io.TextIOWrapper(io.BytesIO(), encoding=codec.name).close()
    except (LookupError, TypeError) as exc:
        raise ValueError(f'无效的文本编码 {name!r}，请检查 --encoding') from exc
    return 'utf-8-sig' if codec.name == 'utf-8' else codec.name


def _decode_error(source, exc, end=None):
    offset = '' if end is None else f'，字节偏移 {end - len(exc.object) + exc.start}'
    bad = exc.object[exc.start:exc.end].hex()
    return ValueError(
        f'{source} 无法按 {exc.encoding} 解码{offset}（0x{bad}）。'
        '请核对源文件的编码，例如西欧 Windows 词表用 --encoding cp1252，'
        '简体中文 GBK 词表用 --encoding gb18030。也可用 --skip-invalid 跳过坏行。'
    )


# A lone surrogate is not a Unicode scalar. Unlike U+FFFD, it cannot collide
# with a valid character in a UTF-8/16/32 text file. Let the text decoder do
# newline handling so multibyte encodings and split input buffers still work.
_BAD_BYTE = '\udc00'


def _mark_bad_byte(exc):
    if not isinstance(exc, UnicodeDecodeError):
        raise exc
    return _BAD_BYTE, exc.end


def _errors(skip_invalid):
    if not skip_invalid:
        return 'strict'
    codecs.register_error('fastdict_bad_byte', _mark_bad_byte)
    return 'fastdict_bad_byte'


class _ValidRows:
    def __init__(self, lines, *, keep_numbers=False):
        self.lines = lines
        self.keep_numbers = keep_numbers
        self.skipped = 0

    def __iter__(self):
        for line in self.lines:
            if _BAD_BYTE in line:
                self.skipped += 1
                if self.keep_numbers:
                    yield ''  # build ignores blank rows but keeps source line numbers.
            else:
                yield line


@contextmanager
def _word_stream(path, encoding, skip_invalid=False):
    with open(path, 'rb') as raw:
        codec = _input_encoding(encoding, raw.peek(4)[:4])
        with io.TextIOWrapper(raw, encoding=codec, errors=_errors(skip_invalid)) as src:
            try:
                yield src
            except UnicodeDecodeError as exc:
                # TextIOWrapper reports a position *inside the decoder's chunk*.
                raise _decode_error(path, exc, raw.tell()) from exc


def read_words(path: str | Path, encoding: str | None = None, *,
               skip_invalid: bool = False) -> Iterable[str]:
    """Stream decoded rows. Optionally skip whole rows with decoding errors."""
    with _word_stream(path, encoding, skip_invalid) as src:
        yield from (_ValidRows(src) if skip_invalid else src)


class _BuildProgress:
    """Throttle terminal refreshes and write sparse, line-based logs off-terminal."""

    def __init__(self, source):
        self.raw = source.buffer
        self.size = os.fstat(self.raw.fileno()).st_size if self.raw.seekable() else 0
        self.tty = sys.stderr.isatty()
        self.stage = 'index'
        self.started = monotonic()
        self.refresh = 0
        self.done = 0
        self.width = 0

    def _render(self, now, final=False):
        indexing = self.stage == 'index'
        label = '[1/2] 生成索引' if indexing else '[2/2] 排序写入'
        unit = '词条' if indexing else '记录'
        done = self.done
        elapsed = now - self.started
        if final:
            status = f'100%  {done:,} {unit}  {elapsed:.1f}s'
        else:
            # TextIOWrapper reads ahead. Reserve 100% for the real phase boundary.
            fraction = None
            if indexing and self.size:
                fraction = self.raw.tell() / self.size
            elif not indexing and self.total:
                fraction = done / self.total
            status = f'{done:,} {unit}'
            if fraction is not None:
                status = f'{min(99.9, 100 * fraction):5.1f}%  ' + status
            if done and elapsed > 0:
                status += f'  {done / elapsed:,.0f}/s'
                if fraction and fraction < 1:
                    status += f'  预计剩余 {elapsed * (1 - fraction) / fraction:.0f}s'
        line = f'{label}  {status}'
        if self.tty:
            line = '\r' + line.ljust(self.width)
            self.width = 0 if final else len(line) - 1
        print(line, file=sys.stderr, flush=True, end='\n' if final or not self.tty else '')

    def __call__(self, stage, done, total):
        now = monotonic()
        if stage != self.stage:
            self._render(now, final=True)
            self.stage, self.started, self.refresh = stage, now, 0
        self.done, self.total = done, total
        if now >= self.refresh and (total is None or done < total):
            self._render(now)
            self.refresh = now + (0.25 if self.tty else 5)

    def finish(self, success):
        if success:
            self._render(monotonic(), final=True)
        elif self.tty and self.width:
            print(file=sys.stderr)


def _query_lines(stream):
    try:
        for line in stream:
            yield line.rstrip('\r\n')
    except UnicodeDecodeError as exc:
        raise _decode_error('标准输入', exc) from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = parser.add_subparsers(dest='command', required=True)
    b = subs.add_parser('build', help='从纯文本或 TSV 建索引')
    b.add_argument('source', type=Path)
    b.add_argument('index', type=Path)
    b.add_argument('-e', '--encoding', help='词表编码，默认 UTF-8，自动识别 UTF-8/16/32 BOM')
    b.add_argument('-k', '--max-edits', type=int, choices=(1, 2), default=2)
    b.add_argument('--width', type=int, default=9, help='生成候选时保留的最多字符数，默认 9')
    b.add_argument('--fold', action='store_true', help='忽略大小写，并做 NFC 规范化')
    b.add_argument('--replace', action='store_true', help='覆盖旧索引')
    b.add_argument('-q', '--quiet', action='store_true', help='隐藏建库进度，保留结果摘要')
    q = subs.add_parser('query', help='输入一个或多个词，省略则从 stdin 逐行读入')
    q.add_argument('index', type=Path)
    q.add_argument('words', nargs='*')
    q.add_argument('-e', '--encoding', help='从标准输入读取查询词时使用的编码')
    q.add_argument('-k', '--max-edits', type=int, choices=(0, 1, 2))
    q.add_argument('-n', '--limit', type=int, default=10)
    for cmd in (b, q):
        cmd.add_argument('--skip-invalid', action='store_true',
                         help='跳过无法解码的整行，结束时报告跳过的行数')
    args = parser.parse_args()
    try:
        if args.command == 'build':
            if args.source.resolve() == args.index.resolve():
                parser.error('词表与索引不能是同一个文件')
            with _word_stream(args.source, args.encoding, args.skip_invalid) as src:
                progress = None if args.quiet else _BuildProgress(src)
                rows = _ValidRows(src, keep_numbers=True) if args.skip_invalid else src
                success = False
                try:
                    count = build(args.index, rows, max_edits=args.max_edits,
                                  width=args.width, fold=args.fold, replace=args.replace,
                                  progress=progress)
                    success = True
                finally:
                    if progress is not None:
                        progress.finish(success)
            skipped = f'，跳过 {rows.skipped:,} 行' if args.skip_invalid else ''
            print(f'{count:,} 条，索引 {args.index.stat().st_size / 2**20:.2f} MiB{skipped}')
        else:
            words = args.words
            if not words:
                if args.encoding or not sys.stdin.isatty():
                    sys.stdin.reconfigure(encoding=_input_encoding(args.encoding),
                                          errors=_errors(args.skip_invalid))
                elif args.skip_invalid:
                    sys.stdin.reconfigure(errors=_errors(True))
                words = _query_lines(sys.stdin)
                if args.skip_invalid:
                    words = _ValidRows(words)
            with FastDict(args.index) as db:
                for word in words:
                    found = db.find(word, args.max_edits, args.limit)
                    print(json.dumps({'query': word, 'hits': [h._asdict() for h in found]},
                                     ensure_ascii=False), flush=True)
            if args.skip_invalid and not args.words:
                print(f'跳过 {words.skipped:,} 行', file=sys.stderr)
    except (OSError, ValueError, RuntimeError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
