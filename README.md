# FastDict · 大词典查词与拼写纠错

适合重复查询很少改动的字符串键。常用的输入是 UTF-8 词表、带释义的 TSV，或现有 Python 字典的键。支持中文、英文、数字和混合字符。Python 3.10 以上，64 位小端系统。

## 一分钟试用

进入项目目录后即可运行，标准库就够用。大词典建议安装 NumPy 加速建索引，并用 RapidFuzz 加速候选校验。

```sh
python -m pip install numpy rapidfuzz
python fastdict.py build sample.tsv demo.idx
python fastdict.py query demo.idx chemsitry 苯酸 -n 1
```

第一条命令可省略。输出逐行给出查询词和结果。

```json
{"query": "chemsitry", "hits": [{"key": "chemistry", "value": "化学", "distance": 1}]}
{"query": "苯酸", "hits": [{"key": "苯甲酸", "value": "benzoic acid", "distance": 1}]}
```

连续查很多词，省去每次启动 Python 的时间。

```sh
python fastdict.py query demo.idx -n 5
```

逐行输入，回车即查。也可以在支持输入重定向的终端使用 `python fastdict.py query demo.idx < queries.txt`。退出时发送 EOF。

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

索引只有一个文件，通过 mmap 只读映射，打开时无需把所有词转成 Python 对象。建库时按哈希分成 128 份，逐份排序。内存用量与最大分片有关，目录需支持临时文件与硬链接（默认发布方式）。键变动后需要重建，建议为建库和临时文件预留约两倍索引大小的空闲空间。单个索引最多容纳 2³² 条记录。

每个键生成的删除组合数随 width 的平方增长（两处容错）。查询性能取决于候选数和缓存。大量极短词、重复键或固定首尾的长编号可能让许多键共用相同特征，最坏情况会校验整个词典。候选去重集合也会占用相应内存。需要用自己的词表和查询分布评估。

## 复核与测速

```sh
python -m unittest -v verify_test
python -S -m unittest -v verify_test
python benchmark.py
python benchmark.py -k 1
python -m pip install cmudict
python benchmark.py --cmu
```

测试将索引结果与独立编写的完整距离矩阵比较，覆盖中英文、交换、长键截断边界、空查询、Unicode 折叠、重复键与重建失败。加 `-S` 可在常规 Python 环境中测试不加载第三方包的路径。

基准脚本会在临时目录建库，结束时自动删除。默认生成 100 万条键，每条含 6 个随机小写字母和 6 位十进制序号。可用 `--size 100000` 缩小规模。另一个数据集取自 cmudict，词条去重，查询从长度至少为 2 的词中抽样。各组预热 100 次后测 2,000 次，模糊查询随机替换 1 或 2 个不同位置，按相同的容错上限取前 5 项。计时包含 Python 方法调用及返回结果，不含进程启动、开库或打印。

下表是一次 Linux x86-64 运行结果。处理器为 AMD EPYC 9V74，Python 3.12.16，NumPy 2.3.5，RapidFuzz 4.0.1，cmudict 1.1.3。查询栏为中位数和 P95，单位微秒。合成数据的建库时间含生成键，CMU 的建库时间不含加载词表。

| 数据及容错上限 | 索引大小 | 建库耗时 | 精确 | 一处 | 两处 |
| --- | ---: | ---: | ---: | ---: | ---: |
| CMU 126,052 条，2 | 33.65 MiB | 2.33 s | 2.58 / 4.94 | 14.83 / 27.22 | 61.12 / 175.84 |
| 合成 100 万条，2 | 384.02 MiB | 27.66 s | 4.60 / 15.47 | 19.54 / 30.83 | 74.24 / 100.18 |
| 合成 100 万条，1 | 111.35 MiB | 8.32 s | 3.04 / 7.54 | 17.15 / 21.94 | — |

## 相关项目

- [SymSpellPy](https://github.com/mammothb/symspellpy) 提供对称删除纠错和词频排序。
- [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz) 提供多种高效的字符串距离计算。本程序在可用时调用它的 OSA 实现。
