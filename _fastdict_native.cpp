// CPython kernels for FastDict's FDICT01 format. Each call owns all of its
// scratch space. Python schedules ordered batches and handles file I/O.
#define PY_SSIZE_T_CLEAN
#define NOMINMAX
#include <Python.h>

#include <algorithm>
#include <array>
#include <cstdint>
#include <cstring>
#include <exception>
#include <new>
#include <string_view>
#include <vector>

namespace {
using u32 = std::uint32_t;
using u64 = std::uint64_t;
constexpr unsigned shard_bits = 7;
constexpr unsigned shards = 1u << shard_bits;
constexpr unsigned max_width = 64;
constexpr unsigned max_codes = 2 + max_width * (max_width + 1) / 2;
constexpr u32 mask = 0xfffffffcu;

// Reacquire the GIL even if allocation inside the kernel throws.
struct Unlocked {
    PyThreadState* saved = PyEval_SaveThread();
    ~Unlocked() { PyEval_RestoreThread(saved); }
};

// IEEE CRC-32 as used by zlib.crc32, with no external C library dependency.
constexpr auto make_crc_table() {
    std::array<u32, 256> table{};
    for (unsigned i = 0; i < table.size(); ++i) {
        u32 x = i;
        for (int bit = 0; bit < 8; ++bit)
            x = (x >> 1) ^ ((x & 1) ? 0xedb88320u : 0);
        table[i] = x;
    }
    return table;
}
constexpr auto crc_table = make_crc_table();

inline u32 update(u32 state, unsigned char byte) {
    return (state >> 8) ^ crc_table[(state ^ byte) & 255];
}

// Pack one UTF-8 scalar in a uint32, first byte low. Continuations are
// nonzero. A do-while makes U+0000 a real one-byte character too.
inline u32 append_char(u32 state, u32 ch) {
    do {
        state = update(state, static_cast<unsigned char>(ch));
        ch >>= 8;
    } while (ch);
    return state;
}

struct Key {
    std::string_view bytes;
    std::size_t length;  // Unicode code points
};

using Parts = std::array<std::vector<u64>, shards>;

void generate_key(const Key& key, u32 id, unsigned width, unsigned edits, Parts& parts) {
    // The input comes from PyUnicode_AsUTF8AndSize, hence is valid UTF-8.
    // Keep complete code points from both ends, exactly as _deletions does.
    const auto* bytes = reinterpret_cast<const unsigned char*>(key.bytes.data());
    const unsigned size = static_cast<unsigned>(std::min<std::size_t>(key.length, width));
    const unsigned head = (width + 1) / 2;
    u32 chars[max_width];
    std::size_t pos = 0;
    for (unsigned i = 0; i < size; ++i) {
        if (i == head && key.length > width) {
            pos = key.bytes.size();
            for (unsigned tail = width / 2; tail; --tail) {
                do { --pos; } while ((bytes[pos] & 0xc0) == 0x80);
            }
        }
        u32 ch = bytes[pos++];
        if (ch >= 0x80) {
            for (unsigned shift = 8; pos < key.bytes.size() &&
                 (bytes[pos] & 0xc0) == 0x80; shift += 8)
                ch |= u32(bytes[pos++]) << shift;
        }
        chars[i] = ch;
    }

    // Reuse CRC prefixes. Each two-deletion key extends the current
    // single-deletion prefix with just the suffix after the second gap.
    u32 prefix[max_width + 1];
    prefix[0] = ~u32(0);
    for (unsigned i = 0; i < size; ++i)
        prefix[i + 1] = append_char(prefix[i], chars[i]);

    u32 exact = prefix[size];
    if (key.length > width) {
        exact = ~u32(0);
        for (unsigned char byte : key.bytes) exact = update(exact, byte);
    }
    u32 codes[max_codes];
    unsigned n = 0;
    codes[n++] = (~exact & mask) | 3u;
    codes[n++] = ~prefix[size] & mask;
    for (unsigned i = 0; i < size; ++i) {
        if (i && chars[i] == chars[i - 1]) continue;
        u32 state = prefix[i];
        for (unsigned j = i + 1; j < size; ++j) {
            if (edits == 2 && (j == i + 1 || chars[j] != chars[j - 1])) {
                u32 two = state;
                for (unsigned k = j + 1; k < size; ++k)
                    two = append_char(two, chars[k]);
                codes[n++] = (~two & mask) | 2u;
            }
            state = append_char(state, chars[j]);
        }
        codes[n++] = (~state & mask) | 1u;
    }

    // Match Python's set semantics even for repeated letters and hash collisions.
    std::sort(codes, codes + n);
    for (unsigned j = 0; j < n; ++j) {
        if (j && codes[j] == codes[j - 1]) continue;
        parts[codes[j] >> (32 - shard_bits)].push_back((u64(codes[j]) << 32) | id);
    }
}

PyObject* generate(PyObject*, PyObject* args) {
    PyObject* words;
    long long first;
    int width, edits;
    if (!PyArg_ParseTuple(args, "O!Lii:generate", &PyTuple_Type, &words,
                          &first, &width, &edits)) return nullptr;
    const Py_ssize_t n = PyTuple_GET_SIZE(words);
    if (first < 0 || u64(first) + u64(n) > (u64(1) << 32) ||
        width < 3 || width > int(max_width) || (edits != 1 && edits != 2)) {
        PyErr_SetString(PyExc_ValueError, "invalid row range, width or edit count");
        return nullptr;
    }
    try {
        // args owns the immutable tuple; its strings and cached UTF-8 data
        // stay alive until this function returns. No Python calls while unlocked.
        std::vector<Key> keys;
        keys.reserve(n);
        for (Py_ssize_t i = 0; i < n; ++i) {
            PyObject* word = PyTuple_GET_ITEM(words, i);
            if (!PyUnicode_Check(word)) {
                PyErr_SetString(PyExc_TypeError, "expected Unicode keys");
                return nullptr;
            }
            Py_ssize_t len;
            const char* data = PyUnicode_AsUTF8AndSize(word, &len);
            if (!data) return nullptr;
            keys.push_back({{data, std::size_t(len)}, std::size_t(PyUnicode_GET_LENGTH(word))});
        }
        Parts parts;
        {
            Unlocked unlocked;
            const auto estimate = 2 + width + (edits == 2 ? width * (width - 1) / 2 : 0);
            for (auto& part : parts) part.reserve(keys.size() * estimate / shards);
            u32 id = static_cast<u32>(first);
            for (const auto& key : keys) generate_key(key, id++, width, edits, parts);
        }
        PyObject* result = PyTuple_New(shards);
        if (!result) return nullptr;
        for (unsigned i = 0; i < shards; ++i) {
            const auto& part = parts[i];
            PyObject* data = PyBytes_FromStringAndSize(
                reinterpret_cast<const char*>(part.data()), Py_ssize_t(part.size() * sizeof(u64)));
            if (!data) {
                Py_DECREF(result);
                return nullptr;
            }
            PyTuple_SET_ITEM(result, i, data);
        }
        return result;
    } catch (const std::bad_alloc&) {
        return PyErr_NoMemory();
    } catch (const std::exception& ex) {
        PyErr_SetString(PyExc_RuntimeError, ex.what());
        return nullptr;
    }
}

// memcpy avoids assuming that the char storage in a Python bytes object is
// aligned for uint64_t. The on-disk format requires a little-endian host.
inline u64 load(const char* data, std::size_t i) {
    u64 value;
    std::memcpy(&value, data + i * sizeof(value), sizeof(value));
    return value;
}
inline void put(char* data, std::size_t i, u64 value) {
    std::memcpy(data + i * sizeof(value), &value, sizeof(value));
}

void starts(std::vector<std::size_t>& histogram) {
    std::size_t pos = 0;
    for (auto& count : histogram) {
        const auto length = count;
        count = pos;
        pos += length;
    }
}

// Row IDs are already ordered because the writer consumes batches in order.
// All rows in a shard share the top 7 bits. A stable radix sort on the
// remaining 25 code bits therefore sorts the complete 64-bit postings.
void sort_codes(const char* input, std::size_t n, char* output) {
    std::vector<u64> scratch(n);
    if (n < 4096) {
        if (!n) return;
        std::memcpy(scratch.data(), input, n * sizeof(u64));
        std::sort(scratch.begin(), scratch.end());
        std::memcpy(output, scratch.data(), n * sizeof(u64));
        return;
    }
    constexpr unsigned low_bits = 12;
    // Do not put ~96 KiB of histograms on a worker's stack.
    std::vector<std::size_t> low(1u << low_bits);
    std::vector<std::size_t> high(1u << (32 - shard_bits - low_bits));
    auto lo = [&](u64 v) { return (v >> 32) & (low.size() - 1); };
    auto hi = [&](u64 v) { return (v >> (32 + low_bits)) & (high.size() - 1); };
    for (std::size_t i = 0; i < n; ++i) {
        u64 v = load(input, i);
        ++low[lo(v)];
        ++high[hi(v)];
    }
    starts(low);
    starts(high);
    for (std::size_t i = 0; i < n; ++i) {
        u64 v = load(input, i);
        scratch[low[lo(v)]++] = v;
    }
    for (u64 v : scratch) put(output, high[hi(v)]++, v);
}

PyObject* pack(PyObject*, PyObject* args) {
    PyObject* data;
    int bits, shard;
    long long base;
    if (!PyArg_ParseTuple(args, "O!iiL:pack", &PyBytes_Type, &data,
                          &bits, &shard, &base)) return nullptr;
    const Py_ssize_t len = PyBytes_GET_SIZE(data);
    if (len % 8 || bits < int(shard_bits) || bits > 30 ||
        shard < 0 || shard >= int(shards) || base < 0) {
        PyErr_SetString(PyExc_ValueError, "invalid shard buffer or parameters");
        return nullptr;
    }
    const std::size_t n = std::size_t(len) / 8;
    const std::size_t buckets = std::size_t(1) << (bits - shard_bits);
    const char* input = PyBytes_AS_STRING(data);
    PyObject* rows = PyBytes_FromStringAndSize(nullptr, len);
    if (!rows) return nullptr;
    PyObject* offsets = PyBytes_FromStringAndSize(nullptr, Py_ssize_t(buckets * 8));
    if (!offsets) {
        Py_DECREF(rows);
        return nullptr;
    }
    char* output = PyBytes_AS_STRING(rows);
    char* dir = PyBytes_AS_STRING(offsets);
    try {
        Unlocked unlocked;
        sort_codes(input, n, output);
        std::size_t pos = 0;
        for (std::size_t b = 0; b < buckets; ++b) {
            u64 target = (u64(shard) * buckets + b) << (64 - bits);
            while (pos < n && load(output, pos) < target) ++pos;
            put(dir, b, u64(base) + pos);
        }
    } catch (const std::bad_alloc&) {
        Py_DECREF(rows);
        Py_DECREF(offsets);
        return PyErr_NoMemory();
    } catch (const std::exception& ex) {
        Py_DECREF(rows);
        Py_DECREF(offsets);
        PyErr_SetString(PyExc_RuntimeError, ex.what());
        return nullptr;
    }
    return Py_BuildValue("(NN)", rows, offsets);
}

PyMethodDef methods[] = {
    {"generate", generate, METH_VARARGS, "Build posting shards for an ordered tuple of Unicode keys."},
    {"pack", pack, METH_VARARGS, "Sort an ordered shard and construct its bucket directory."},
    {nullptr, nullptr, 0, nullptr}
};
PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_fastdict_native", nullptr, -1, methods,
    nullptr, nullptr, nullptr, nullptr
};
}  // namespace

PyMODINIT_FUNC PyInit__fastdict_native() { return PyModule_Create(&module); }
