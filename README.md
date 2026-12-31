# FastDict · 大词典查词与拼写纠错

适合重复查询很少改动的字符串键。输入可以是 UTF-8 词表、带释义的 TSV，或现有 Python 字典的键。支持中文、英文和混合 Unicode 文本。需要 Python 3.10 以上和 64 位小端系统。建库可选 C++17 多线程加速，查询只需 Python。两种建库方式共用原有索引格式。

## 一分钟试用

进入项目目录后即可运行。建库与普通查询只需标准库，已有索引可以直接用。运行 `python fastdict.py` 查看命令，运行 `python fastdict.py query --help` 查看查询选项。

```sh
python fastdict.py build sample.tsv demo.idx
python fastdict.py query demo.idx 硫酸铜
python fastdict.py query demo.idx
```

最后一条命令会让索引保持打开，输入一个词后按回车即可查词。试试 `chemsitry` 或 `苯酸`。结果中的“差 1”指一次插入、删除、替换或相邻字符交换，耗时只计算查询。输入 `/q` 退出。

| 连续查词时输入 | 功能 |
| --- | --- |
| `/k 0`、`/k 1`、`/k 2` | 切换精确或模糊查询，受建库上限约束，立即重查上一个词 |
| `/n 5` | 最多显示 5 条，立即重查上一个词 |
| `/show 2` | 展开第 2 条，显示完整键和释义 |
| `//abc` | 按字面查询 `/abc` |
| `/help`、`/q` | 查看帮助、退出 |

`python fastdict.py info demo.idx` 可查看词条数、文件大小、大小写规则、最大编辑距离和索引宽度。设置环境变量 `NO_COLOR=1` 可关闭颜色。可选安装 NumPy 加速 Python 版排序，或安装 RapidFuzz 加速查询时的距离校验。

## 即时查词

想边输入边看候选词，可以在完整项目目录里安装可选的终端组件。无需重新编译 C++ 扩展。

```sh
python -m pip install "prompt_toolkit>=3.0.43,<4"
python fastdict.py live demo.idx --preload
```

短暂停顿后自动查询。用 **↑ ↓** 选词，**Enter** 展开或收起释义，展开后用方向键滚动。**Ctrl+U** 清空，**Ctrl+C** 退出。试着输入 `chemsitry`，候选词 `chemistry` 中互换了位置的 `is` 会显示下划线。启用 `--fold` 的索引会关闭这项标记，避免大小写折叠造成字符错位。

同一时间只运行一次查找。等待远程盘时可以继续输入，过时的结果会丢弃，随后只查最新的输入。退出时会等正在执行的查找结束。远程索引较大、内存不足时，可用普通 `query` 在按回车时才查。两种模式都支持 `-k`、`-n` 和 `--preload`。

## 脚本与批量查询

在终端中直接查词默认显示排版后的结果。接入管道或重定向时默认沿用原来的 JSON Lines 格式，每个输入词对应一行，`/q` 等也按普通词条查询。`--json` 可以在终端中强制使用该格式，`--text` 可以将可读结果写到文件。

```sh
python fastdict.py query demo.idx chemsitry 苯酸 -n 1 --json
```

```json
{"query": "chemsitry", "hits": [{"key": "chemistry", "value": "化学", "distance": 1}]}
{"query": "苯酸", "hits": [{"key": "苯甲酸", "value": "benzoic acid", "distance": 1}]}
```

在支持输入重定向的终端中可以直接处理一整份词表。

```sh
python fastdict.py query demo.idx -n 5 < queries.txt > results.jsonl
```

可读模式会转义词条中的控制字符。需要无损读取原始字段时用 JSON。

## 远程盘与内存预载

如果索引在网络共享盘上，建议用一个进程连续查询。

```sh
python fastdict.py query words.idx --preload
```

默认查询通过 `mmap` 按需访问索引。加上 `--preload` 后，程序会顺序读完整个索引，关闭源文件，再从独立的内存副本查询。启动会多花一次完整读取的时间，内存需求约为索引大小加上程序和查询开销。预载后即使远程盘断开也能继续查。远端内容更新后，需要重新打开索引。若只查一个词，通常保留默认方式更合适。

建库时，默认按块缓冲读取词表，逐行解码处理。`build --preload` 会先将原始词表完整读进内存，再解码和建库。若输出也在远程盘上，可用 `--temp-dir` 将反复读写的临时分片放到已有的本地目录，最终索引仍写入指定位置。这两个选项可以独立使用。

```powershell
python fastdict.py build Z:\words.txt Z:\words.idx --preload --temp-dir "$env:TEMP"
```

```sh
python fastdict.py build /mnt/share/words.txt /mnt/share/words.idx --preload --temp-dir /tmp
```

Python 接口也可分别指定输入词表和查询索引的预载方式。

```python
from fastdict import FastDict, build, read_words
import tempfile

build("words.idx", read_words("words.txt", preload=True), temp_dir=tempfile.gettempdir())
with FastDict("words.idx", preload=True) as db:
    print(db.find("chemsitry", limit=1))
```

预载需要可用内存充足，预载期间请避免原地改写文件。命令行将预载进度写入标准错误流。`FastDict(..., preload=True, progress=callback)` 按已读取字节数和总字节数调用 `callback(done, total)`。

## C++ 多线程建库

在含有 `pyproject.toml` 的项目目录中，使用运行程序的同一个 Python 环境安装。建议在虚拟环境中操作。需要 CPython 的开发头文件和支持 C++17 的编译器。Linux 可用 GCC 或 Clang，macOS 可用 Xcode 命令行工具，Windows 可用 Visual Studio 的 C++ 桌面开发工具。扩展无需 NumPy 或第三方 C++ 库。

```sh
python -m pip install .
python fastdict.py build sample.tsv native.idx --backend cpp --threads 4
python fastdict.py query native.idx 苯酸 -n 1
```

安装后，原有 `build(path, lines)` 和命令行都会自动优先使用扩展。还可直接运行 `fastdict build`。需要同时安装即时查词组件时使用 `python -m pip install ".[live]"`。更新 C++ 源码后需重新安装。若要在源码目录内编译，可在装有 setuptools 的环境中执行 `python setup.py build_ext --inplace`。没有编译器时，跳过安装，直接运行 `python fastdict.py` 即可。已建好的索引无需重建。

```python
from fastdict import build, read_words

build("words.idx", read_words("words.txt"), backend="cpp", threads=4)
```

Python 在调用线程依次解码、分配行号、执行可选的大小写折叠和 NFC 规范化。C++ 在释放 GIL 后按 Unicode 码点生成删除组合，并行排序各分片。批次始终按输入顺序写入，所以同距离词条的顺序保持不变。进度回调也在调用线程执行。若工作线程失败，本次构建会中止，已存在的索引保持原样。

## 建库进度

`build` 默认分两个阶段显示进度、处理速度和当前阶段预计剩余时间。第一阶段生成索引，按已读取的文件字节估算百分比，同时显示已处理的词条数。第二阶段排序写入，按已写入的索引记录数计算。一个词条可能对应多条记录。程序只读一遍词表，输入缓冲可能让第一阶段的百分比略微超前。

终端每秒最多原地刷新约 4 次，重定向时约每 5 秒输出一行，阶段开始和结束会单独提示。进度写入标准错误流，摘要写入标准输出。若只想看摘要，可用 `python fastdict.py build words.txt words.idx --quiet`。

## 换成自己的词典

纯文本每行一个键，或每行一个键、一个制表符和一个值，无表头。值可含制表符。忽略空行，不去掉空格。没有值时返回 None，有制表符但值留空时返回空字符串。键须非空，不能含制表符或换行。

### 遇到 UTF-8 解码错误

建库默认使用 UTF-8，并自动识别带 BOM 的 UTF-8、UTF-16 和 UTF-32。旧词表可以用 `-e` 或 `--encoding` 指定实际编码。以下命令分别适用于 Windows 西欧词表和简体中文 GBK 词表。

```sh
python fastdict.py build words.txt words.idx --encoding cp1252
python fastdict.py build chinese.tsv chinese.idx --encoding gb18030
```

例如西欧 Windows 编码的 `piñata` 含有字节 `0xf1`。一个字节无法唯一确定编码。请按文件来源或编辑器显示的编码选择，也可指定 `latin-1` 等 Python 支持的文本编码。读取失败会报告文件名和从 0 开始的字节偏移，并保留原有索引。程序不静默忽略或替换解码失败的字符。若文件包含混合编码，先统一转为 UTF-8。

建库完成后，索引与原文件编码无关。只有在从非 UTF-8 标准输入批量读取查询词时，才需要在查询命令中加 `--encoding`。例如 `python fastdict.py query words.idx --encoding cp1252 < queries.txt`。Python 接口可以直接用 `build("words.idx", read_words("words.txt", encoding="cp1252"))`，两个函数都从 `fastdict` 导入。

### 跳过无法解码的行

若词表只含少量损坏的行，可用 `--skip-invalid` 继续建库。该选项可与 `--encoding`、`--quiet` 一起使用。

```sh
python fastdict.py build words.txt words.idx --skip-invalid
python fastdict.py query words.idx --skip-invalid < queries.txt
```

键或值中只要有字节无法解码，整行就会跳过。同一行有多处错误也只计一次。正常编码的字符（包括 `�`）原样保留。建库摘要显示跳过的行数，批量查询则把数量写到标准错误流，标准输出仅含有效查询的 JSON。空键等格式错误仍会报错。若跳过的行很多，先检查词表编码。

Python 中用 `build("words.idx", read_words("words.txt", skip_invalid=True))` 跳过文件解码失败的行。若输入已经是 Python 字符串迭代器，可用 `build("words.idx", rows, skip_invalid=True)` 跳过无法编码为 UTF-8 的字符串。

| 参数 | 用法 |
| --- | --- |
| 建库 `--backend auto` | 默认优先 C++，无法导入扩展时用 Python。`cpp` 强制启用扩展，缺失时明确报错。`python` 强制使用原有 Python 实现 |
| 建库 `-j 4` 或 `--threads 4` | C++ 工作线程上限。0 自动选择，最多 8 个。1 为串行，手动可选 1–64。Python 后端始终串行 |
| 建库 `-k 1` | 仅容许一处错误，节省空间。默认建到两处 |
| 建库 `--fold` | 用 Unicode casefold 和 NFC 忽略大小写与部分编码差异。默认保留原样，例如 CO、Co 分开处理 |
| 建库 `--width 9` | 控制候选索引的键长度。长键取前 5 和后 4 个字符。首尾重复度高时可试 12 或更长，索引也会变大 |
| 建库 `--replace` | 重建并替换旧索引。若未指定，已有文件不会被覆盖 |
| 建库 `-q` 或 `--quiet` | 隐藏进度，保留摘要和错误信息 |
| 建库、标准输入查询 `--skip-invalid` | 跳过解码失败的整行并统计数量。默认遇错停止 |
| 查询 `-k 0`、`-k 1`、`-k 2` | 精确、至多一处、至多两处。默认用建库时的上限 |
| 查询 `-n 5` | 最多返回 5 项，默认 10。只取最优一项用 `-n 1`，命中精确键就停止 |

## 在 Python 中调用

库函数默认静默。需要进度时，向 `build` 传入 `progress=回调函数`，回调依次接收阶段名、已完成数、总数。阶段 `index` 报告词条数，流式读入时总数为 `None`。阶段 `pack` 报告索引记录数，空词典的总数为 0。以 `build` 成功返回作为索引可用的标志。

```python
from fastdict import FastDict, build

# 只需构建一次。下一次运行可跳过这两行。
with open("sample.tsv", encoding="utf-8-sig") as f:
    build("terms.idx", f)

with FastDict("terms.idx") as db:
    print(db.exact("Co"))                      # Hit(key='Co', value='钴', distance=0)
    print(db.find("chemsitry", limit=1))       # chemistry
    print(db.find("硫酸酮", max_edits=1))      # 硫酸铜、硫酸钠
    print(db.find("没有这个键", limit=1))       # []
```

如果原数据已经是 Python 字典，精确命中可直接取值，缺失时再查索引。这样值可以是任意 Python 对象。

```python
from fastdict import FastDict, build

data = {"chemistry": {"id": 17}, "physics": {"id": 28}}
build("keys.idx", data.keys())  # 键集合或排序改变后重建
with FastDict("keys.idx") as db:
    q = "chemsitry"
    if q in data:
        result = data[q]
    else:
        hits = db.find(q, limit=1)
        result = data[hits[0].key] if hits else None
    print(result)
```

## 匹配规则与性能界限

距离采用 OSA（Optimal String Alignment），每次插入、删除、替换或相邻字符交换计 1。它限制重复编辑同一片段，例如 CA 到 ABC 的 OSA 距离为 3。按 Unicode 码点计算，不识别同义词、拼音或字形相似性。按距离升序，再按词条在原文件中的顺序返回。重复词条保留。若希望优先推荐常用词，可把原文件按词频从高到低排列。

同一处替换可以通过两边各删一个字符消去。例如 `cat` 和 `cut` 都会得到 `ct`。索引预存这类删除结果的哈希和行号，查询时查共同删法，再用完整键校验距离。哈希碰撞只会带来额外校验。长键只在生成候选时缩短。精确匹配使用完整键的独立标记。

索引只有一个文件，通过 mmap 只读映射，打开时无需把所有词转成 Python 对象。建库时按哈希分成 128 份。C++ 后端根据最大分片的大小和约 128 MiB 的排序工作区预算控制并发，至少处理一份。进程总内存还包括缓冲区、Python 对象等，超大分片本身也可能超过这项预算。内存紧张时可用 `-j 1`。目录需支持临时文件与硬链接（默认发布方式）。键变动后需要重建，建议为建库和临时文件预留约两倍索引大小的空闲空间。单个索引最多容纳 2³² 条记录。

每个键生成的删除组合数随 width 的平方增长（两处容错）。查询性能取决于候选数和缓存。大量极短词、重复键或固定首尾的长编号可能让许多键共用相同特征，最坏情况会校验整个词典。候选去重集合也会占用相应内存。需要用自己的词表和查询分布评估。

## 复核与测速

```sh
python -m unittest -v verify_test test_native test_cli test_live
python benchmark.py --backend python --build-only --repeat 3
python benchmark.py --backend cpp -j 1 --build-only --repeat 3
python benchmark.py --backend cpp -j 4 --build-only --repeat 3
python benchmark.py -k 1
python -m pip install cmudict
python benchmark.py --cmu
```

测试将索引结果与独立编写的完整距离矩阵比较。原生测试逐字节比较 Python 和 C++ 写出的索引，覆盖补充平面字符、组合字符、嵌入的 NUL、长键截断、重复键、并行批次顺序、编码错误与构建失败。没有编译扩展时会跳过原生测试，仍会验证 Python 回退路径。

基准脚本会在临时目录生成词表后再计时，建库用时包含读取和写出，不含生成测试数据。结束后自动清理。默认生成 100 万条键，每条含 6 个随机小写字母和 6 位十进制序号。可用 `--size 100000` 缩小规模。另一个数据集取自 cmudict，词条去重，查询从长度至少为 2 的词中抽样。各组预热 100 次后测 2,000 次，模糊查询随机替换 1 或 2 个不同位置，按相同的容错上限取前 5 项。查询计时包含 Python 方法调用及返回结果，不含进程启动、开库或打印。

### 建库实测

在 Linux x86-64、AMD EPYC 9V74、CPython 3.12.16 和 GCC 14.2 上，读取同一份 100 万条合成 ASCII 键的 UTF-8 词表。使用默认两处容错和宽度 9，每种配置测三次，取建库时间中位数。Python 版使用 NumPy 2.3.5 排序。各次生成的 384.02 MiB 索引均与升级前的原版逐字节一致。

| 建库方式 | 中位耗时 | 相对 Python 加速比 |
| --- | ---: | ---: |
| Python | 24.987 s | 1.0× |
| C++ 单线程 | 3.043 s | 8.2× |
| C++ 四线程 | 1.733 s | 14.4× |
| C++ 八线程 | 1.637 s | 15.3× |

另用 10 万条含汉字、组合字符和 emoji 的 TSV 开启 `--fold` 验证，Python 和 C++ 的单线程、四线程、八线程索引也逐字节相同。实测速率受磁盘、可用内存、键长、字符分布和 CPU 影响。以上加速比只针对建库。

### 历史查询基准

下表是引入 C++ 前的 Python 版结果。Linux x86-64，AMD EPYC 9V74，Python 3.12.16，NumPy 2.3.5，RapidFuzz 4.0.1，cmudict 1.1.3。查询栏为中位数和 P95，单位微秒。旧版合成数据的建库时间含生成键，CMU 的建库时间不含加载词表。

| 数据及容错上限 | 索引大小 | 建库耗时 | 精确 | 一处 | 两处 |
| --- | ---: | ---: | ---: | ---: | ---: |
| CMU 126,052 条，2 | 33.65 MiB | 2.33 s | 2.58 / 4.94 | 14.83 / 27.22 | 61.12 / 175.84 |
| 合成 100 万条，2 | 384.02 MiB | 27.66 s | 4.60 / 15.47 | 19.54 / 30.83 | 74.24 / 100.18 |
| 合成 100 万条，1 | 111.35 MiB | 8.32 s | 3.04 / 7.54 | 17.15 / 21.94 | — |

## 相关项目

- [SymSpellPy](https://github.com/mammothb/symspellpy) 提供对称删除纠错和词频排序。
- [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz) 提供多种高效的字符串距离计算。本程序在可用时调用它的 OSA 实现。
