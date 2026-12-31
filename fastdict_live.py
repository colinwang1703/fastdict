"""Optional, keyboard-driven lookup. Imported only for live queries."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from time import monotonic

from prompt_toolkit import Application
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import FormattedTextControl, HSplit, Layout, Window
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import TextArea


def _clip(text, width):
    used = 0
    for i, ch in enumerate(text):
        used += get_cwidth(ch)
        if used > width or (used == width and i + 1 < len(text)):
            return text[:i] + '…'
    return text


def _wrap(text, width):
    lines = []
    start = used = 0
    for i, ch in enumerate(text):
        size = get_cwidth(ch)
        if used + size > width:
            lines.append(text[start:i])
            start, used = i, 0
        used += size
    return lines + [text[start:]]


def _spelling(query, key, style):
    """One OSA edit can affect one character or a transposed pair in the hit."""
    start = 0
    while start < min(len(query), len(key)) and key[start] == query[start]:
        start += 1
    if len(key) < len(query):  # An extra character in the input has no glyph here.
        return [(style, key)]
    end = start + 1
    if len(key) == len(query) and key[end:] != query[end:]:
        end += 1
    return [(style, key[:start]), (style + ' underline class:near', key[start:end]),
            (style, key[end:])]


def run(db, args, *, color, clean):
    """Run a single lookup worker. The caller owns db until this returns."""
    radius = db.max_edits if args.max_edits is None else args.max_edits
    field = TextArea(multiline=False, wrap_lines=False, prompt=[('class:brand', '  › ')])
    keys = KeyBindings()
    changed = asyncio.Event()
    hits = []
    selected = 0
    detail = None  # None for the list, otherwise the first visible detail line.
    status = '输入后自动查询'

    def on_change(buffer):
        nonlocal hits, selected, detail, status
        hits, selected, detail = [], 0, None
        status = '正在查询…' if buffer.text else '输入后自动查询'
        changed.set()

    field.buffer.on_text_changed += on_change

    async def worker():
        nonlocal hits, status
        loop = asyncio.get_running_loop()
        while True:
            await changed.wait()
            changed.clear()
            if not field.text:
                continue
            await asyncio.sleep(0.12)
            if changed.is_set():
                continue
            start = monotonic()
            try:
                result = await loop.run_in_executor(pool, db.find, field.text, radius, args.limit)
            except Exception as exc:
                if not app.is_done:
                    app.exit(exception=exc)
                return
            # A single event coalesces edits made while a slow disk was busy.
            if not changed.is_set():
                hits = result
                count = f'{len(hits)} 条' if hits else '没有匹配'
                status = f'{count}  ·  {(monotonic() - start) * 1000:.2f} ms'
                app.invalidate()

    def header():
        storage = '内存' if args.preload else '按需读取'
        case = '忽略大小写' if db.fold else '区分大小写'
        columns = app.output.get_size().columns
        name = _clip(clean(args.index.name), max(4, columns // 3))
        left = '  /  ' + name
        room = columns - 12 - get_cwidth(left)
        meta = ''
        for item in (f'{len(db):,} 词条', f'容错 {radius}', storage, case):
            extra = ('  ·  ' if meta else '') + item
            if get_cwidth(meta + extra) + 2 <= room:
                meta += extra
        return [('class:brand', '  FastDict'), ('', left),
                ('class:dim', ' ' * (room - get_cwidth(meta)) + meta)]

    def rule():
        counter = f'{selected + 1} / {len(hits)}' if detail is not None else status
        return [('class:dim', f'──  {counter}  ')]

    @lru_cache(maxsize=1)
    def detail_lines(hit, columns):
        width = max(2, columns - 4)
        value = '（无释义）' if hit.value is None else clean(hit.value)
        return _wrap(clean(hit.key), width) + [''] + _wrap(value or '""', width)

    def body():
        size = app.output.get_size()
        rows = max(1, size.rows - 5)
        if detail is not None:
            lines = detail_lines(hits[selected], size.columns)
            offset = min(detail, max(0, len(lines) - rows))
            return [('', '  ' + '\n  '.join(lines[offset:offset + rows]))]
        result = []
        start = max(0, min(selected - rows // 2, len(hits) - rows))
        width = max(4, size.columns - 11)
        for i, hit in enumerate(hits[start:start + rows], start):
            current = i == selected
            result.append(('class:brand', '  ▎ ' if current else '    '))
            result.append(('class:near', f'差 {hit.distance}  ') if hit.distance
                          else ('class:exact', '精确  '))
            room = width if not hit.value or width < 14 else max(10, width // 2)
            key = _clip(clean(hit.key[:room + 1]), room)
            style = 'bold' if current else ''
            if hit.distance == 1 and not db.fold and key == hit.key:
                result.extend(_spelling(field.text, key, style))
            else:
                result.append((style, key))
            if hit.value is not None:
                gap = max(2, min(24, width // 3) - get_cwidth(key))
                left = width - get_cwidth(key) - gap
                if left > 0:
                    result.append(('' if current else 'class:dim',
                                   ' ' * gap + _clip(clean(hit.value[:left + 1]) or '""', left)))
            result.append(('', '\n'))
        return result[:-1]

    def footer():
        if app.output.get_size().columns < 52:
            return [('class:dim', '  ↑↓  Enter  ^U 清空  ^C 退出')]
        action = '滚动   Enter 返回' if detail is not None else '选择   Enter 详情'
        return [('class:dim', f'  ↑↓ {action}   Ctrl+U 清空   Ctrl+C 退出')]

    @keys.add('up')
    @keys.add('down')
    def move(event):
        nonlocal selected, detail
        step = 1 if event.key_sequence[0].key == Keys.Down else -1
        if detail is None:
            selected = max(0, min(len(hits) - 1, selected + step))
        else:
            size = app.output.get_size()
            last = len(detail_lines(hits[selected], size.columns)) - max(1, size.rows - 5)
            detail = max(0, min(last, detail + step))

    @keys.add('enter')
    def toggle(event):
        nonlocal detail
        if hits:
            detail = 0 if detail is None else None

    @keys.add('c-u')
    def clear(event):
        field.text = ''

    @keys.add('escape')
    @keys.add('c-d')
    @keys.add('c-c')
    @keys.add(Keys.SIGINT)
    def quit_or_back(event):
        if event.key_sequence[0].key == Keys.Escape and detail is not None:
            toggle(event)
        else:
            event.app.exit()

    layout = HSplit([
        Window(FormattedTextControl(header), height=2),
        field,
        Window(FormattedTextControl(rule), char='─', style='class:dim', height=1),
        Window(FormattedTextControl(body)),
        Window(FormattedTextControl(footer), height=1),
    ])
    style = Style.from_dict({'brand': 'bold ansicyan', 'exact': 'bold ansigreen',
                             'near': 'ansiyellow', 'dim': 'ansibrightblack'})
    app = Application(layout=Layout(layout, focused_element=field), key_bindings=keys,
                      full_screen=True, style=style if color else None,
                      color_depth=None if color else ColorDepth.MONOCHROME)
    app.ttimeoutlen = 0.05
    # Cancelling a future doesn't stop a running db.find. Join it before db.close.
    with ThreadPoolExecutor(max_workers=1) as pool:
        app.run(pre_run=lambda: app.create_background_task(worker()))
