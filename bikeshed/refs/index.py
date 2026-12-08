from __future__ import annotations

import contextlib
import json
import mmap
import os
import struct
import zlib
from collections import defaultdict

from .. import t
from .ref import Ref

ANCHOR_INDEX_MAGIC = b"BSAI"
ANCHOR_INDEX_VERSION = 1
JSON_INDEX_MAGIC = b"BSJI"
JSON_INDEX_VERSION = 1
_HEADER_STRUCT = struct.Struct("<4sIII")
_JSON_HEADER_STRUCT = struct.Struct("<4sIIII")
_U32_STRUCT = struct.Struct("<I")
_TWO_U32_STRUCT = struct.Struct("<II")
_EMPTY_SLOT = 0xFFFFFFFF
_CR_BYTE = 13

# The minimum entry is 10 lines long. "For" values can make it longer.
MINIMUM_ENTRY_LINES = 10


class IndexBuildCounts(t.NamedTuple):
    numKeys: int
    numEntries: int


class StaleIndexMtimeError(ValueError):
    """Raised when a binary index file has an older mtime than its source data file."""


def _writeAtomicBinary(path: str, writeFn: t.Callable[[t.BinaryIO], None], *, minMtimeNs: int = 0) -> None:
    """Write a binary index file via a sibling temporary file and atomic `os.replace`."""
    tmpPath = f"{path}.{os.getpid()}.{id(writeFn)}.tmp"
    try:
        with open(tmpPath, "wb") as fh:
            writeFn(fh)
        if minMtimeNs > 0 and os.stat(tmpPath).st_mtime_ns < minMtimeNs:
            os.utime(tmpPath, ns=(minMtimeNs, minMtimeNs))
        os.replace(tmpPath, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmpPath)
        raise


def _writeAnchorIndexFile(
    idxPath: str,
    *,
    numKeys: int,
    tableSize: int,
    hashTable: list[int],
    dataOffsets: list[int],
    keyOffsets: list[int],
    keyChunks: list[bytes],
    minMtimeNs: int = 0,
) -> None:
    def _write(idxf: t.BinaryIO) -> None:
        idxf.write(_HEADER_STRUCT.pack(ANCHOR_INDEX_MAGIC, ANCHOR_INDEX_VERSION, numKeys, tableSize))
        idxf.write(struct.pack(f"<{tableSize}I", *hashTable))
        idxf.write(struct.pack(f"<{numKeys + 1}I", *dataOffsets))
        idxf.write(struct.pack(f"<{numKeys + 1}I", *keyOffsets))
        idxf.write(b"".join(keyChunks))

    _writeAtomicBinary(idxPath, _write, minMtimeNs=minMtimeNs)


def _buildHashTable(keyChunks: list[bytes]) -> tuple[int, list[int]]:
    """
    Build an open-addressing uint32 hash table for `keyChunks`.
    Uses `zlib.crc32` (deterministic across Python processes/PYTHONHASHSEED and fast in C)
    and keeps load factor <= 50% so linear probing stays O(1) and always terminates.
    """
    tableSize = 16
    minSlots = max(16, len(keyChunks) * 2)
    while tableSize < minSlots:
        tableSize <<= 1
    tableMask = tableSize - 1

    hashTable = [_EMPTY_SLOT] * tableSize
    for idx, keyBytes in enumerate(keyChunks):
        slot = zlib.crc32(keyBytes) & tableMask
        while hashTable[slot] != _EMPTY_SLOT:
            slot = (slot + 1) & tableMask
        hashTable[slot] = idx
    return tableSize, hashTable


def _probeHashTable(
    imm: mmap.mmap,
    keyBytes: bytes,
    *,
    htBase: int,
    koffBase: int,
    kblobBase: int,
    tableMask: int,
) -> int | None:
    """Look up `keyBytes` in an open-addressing mmap hash table and return its key index, or None."""
    keyLen = len(keyBytes)
    unpackU32 = _U32_STRUCT.unpack_from
    unpack2U32 = _TWO_U32_STRUCT.unpack_from
    slot = zlib.crc32(keyBytes) & tableMask
    while True:
        keyIdx: int = unpackU32(imm, htBase + slot * 4)[0]
        if keyIdx == _EMPTY_SLOT:
            return None
        ks, ke = unpack2U32(imm, koffBase + keyIdx * 4)
        if ke - ks == keyLen and imm[kblobBase + ks : kblobBase + ke] == keyBytes:
            return keyIdx
        slot = (slot + 1) & tableMask


class _MmapIndexBase:
    """Shared mmap lifecycle, header/table validation, and key probing for binary hash index stores."""

    _MAGIC: t.ClassVar[bytes] = b""
    _VERSION: t.ClassVar[int] = 0
    _HEADER_SIZE: t.ClassVar[int] = 0
    _LABEL: t.ClassVar[str] = ""

    __slots__ = [
        "_closed",
        "_dataMmap",
        "_hashTableBase",
        "_idxMmap",
        "_idxMtimeNs",
        "_keyBlobBase",
        "_keyOffsetsBase",
        "_numKeys",
        "_tableMask",
    ]

    def __init__(self) -> None:
        self._closed = False
        self._idxMmap: mmap.mmap | None = None
        self._idxMtimeNs = 0
        self._dataMmap: mmap.mmap | None = None
        self._numKeys = 0
        self._tableMask = 0
        self._hashTableBase = 0
        self._keyOffsetsBase = 0
        self._keyBlobBase = 0

    def _openIdxMmap(self, idxPath: str) -> mmap.mmap:
        with open(idxPath, "rb") as idxFile:
            st = os.fstat(idxFile.fileno())
            if st.st_size < self._HEADER_SIZE:
                msg = f"Truncated {self._LABEL} index header in {idxPath}"
                raise ValueError(msg)
            self._idxMtimeNs = st.st_mtime_ns
            self._idxMmap = mmap.mmap(idxFile.fileno(), 0, access=mmap.ACCESS_READ)
        return self._idxMmap

    def _initKeyTable(
        self,
        idxPath: str,
        *,
        idxMmap: mmap.mmap,
        magic: bytes,
        version: int,
        numKeys: int,
        tableSize: int,
        payloadTableBytes: int,
    ) -> int:
        """Validate header and key-table bounds, initialize shared offsets, and return the payload table offset."""
        if magic != self._MAGIC or version != self._VERSION:
            msg = f"Unsupported {self._LABEL} index header in {idxPath}: magic={magic!r}, version={version}"
            raise ValueError(msg)
        if tableSize == 0 or (tableSize & (tableSize - 1)) != 0 or numKeys >= tableSize:
            msg = f"Invalid {self._LABEL} index tableSize in {idxPath}: numKeys={numKeys}, tableSize={tableSize}"
            raise ValueError(msg)

        self._numKeys = numKeys
        self._tableMask = tableSize - 1
        self._hashTableBase = self._HEADER_SIZE
        payloadTableBase = self._hashTableBase + tableSize * 4
        self._keyOffsetsBase = payloadTableBase + payloadTableBytes
        self._keyBlobBase = self._keyOffsetsBase + (numKeys + 1) * 4
        if len(idxMmap) < self._keyBlobBase:
            msg = f"Truncated {self._LABEL} index tables in {idxPath}"
            raise ValueError(msg)
        keyBlobSize: int = _U32_STRUCT.unpack_from(idxMmap, self._keyOffsetsBase + numKeys * 4)[0]
        if len(idxMmap) < self._keyBlobBase + keyBlobSize:
            msg = f"Truncated {self._LABEL} index key blob in {idxPath}"
            raise ValueError(msg)
        return payloadTableBase

    def _openDataMmap(self, dataPath: str, expectedDataSize: int, *, checkMtime: bool = True) -> None:
        with open(dataPath, "rb") as dataFile:
            st = os.fstat(dataFile.fileno())
            actualDataSize = st.st_size
            if actualDataSize != expectedDataSize:
                capLabel = self._LABEL[0].upper() + self._LABEL[1:]
                msg = f"{capLabel} index size mismatch for {dataPath}: expected {expectedDataSize} bytes, found {actualDataSize}"
                raise ValueError(msg)
            if checkMtime and self._idxMtimeNs < st.st_mtime_ns:
                capLabel = self._LABEL[0].upper() + self._LABEL[1:]
                msg = f"{capLabel} index is older than {dataPath}"
                raise StaleIndexMtimeError(msg)
            # Guard `actualDataSize > 0` because `mmap.mmap(fd, 0)` raises `ValueError` on empty files.
            if self._numKeys > 0 and actualDataSize > 0:
                self._dataMmap = mmap.mmap(dataFile.fileno(), 0, access=mmap.ACCESS_READ)

    def _probeKey(self, key: str) -> int | None:
        if self._numKeys == 0 or self._idxMmap is None or self._dataMmap is None:
            return None
        return _probeHashTable(
            self._idxMmap,
            key.encode("utf-8"),
            htBase=self._hashTableBase,
            koffBase=self._keyOffsetsBase,
            kblobBase=self._keyBlobBase,
            tableMask=self._tableMask,
        )

    def close(self) -> None:
        """Close the memory maps."""
        if self._closed:
            return
        self._closed = True
        if self._dataMmap is not None:
            self._dataMmap.close()
            self._dataMmap = None
        if self._idxMmap is not None:
            self._idxMmap.close()
            self._idxMmap = None

    def __del__(self) -> None:
        self.close()


class IndexedAnchorStore(_MmapIndexBase):
    """
    O(1) memory-mapped reader for a single `anchors.data` file paired with its
    precomputed binary hash index (`anchors.data.idx`).

    Index layout (little-endian):
      - Header (16 bytes): magic `b"BSAI"`, version `uint32` (1), `numKeys` `uint32`, `tableSize` `uint32` (power of 2)
      - `hashTable`: `tableSize` x `uint32` key indices (`0xFFFFFFFF` = empty slot), probed via `crc32(keyBytes)`
      - `dataOffsets`: `(numKeys + 1)` x `uint32` byte offsets into `anchors.data`
      - `keyOffsets`: `(numKeys + 1)` x `uint32` byte offsets into `keyBlob`
      - `keyBlob`: concatenated UTF-8 bytes of all `numKeys` unique anchor keys
    """

    _MAGIC = ANCHOR_INDEX_MAGIC
    _VERSION = ANCHOR_INDEX_VERSION
    _HEADER_SIZE = _HEADER_STRUCT.size
    _LABEL = "anchor"

    __slots__ = ["_dataOffsetsBase"]

    def __init__(self, dataPath: str, idxPath: str, *, checkMtime: bool = True) -> None:
        super().__init__()
        try:
            idxMmap = self._openIdxMmap(idxPath)
            magic, version, numKeys, tableSize = _HEADER_STRUCT.unpack_from(idxMmap, 0)
            self._dataOffsetsBase = self._initKeyTable(
                idxPath,
                idxMmap=idxMmap,
                magic=magic,
                version=version,
                numKeys=numKeys,
                tableSize=tableSize,
                payloadTableBytes=(numKeys + 1) * 4,
            )
            expectedDataSize: int = _U32_STRUCT.unpack_from(idxMmap, self._dataOffsetsBase + numKeys * 4)[0]
            self._openDataMmap(dataPath, expectedDataSize, checkMtime=checkMtime)
        except Exception:
            self.close()
            raise

    def decodeRefs(self, key: str) -> list[t.Ref]:
        """Look up `key` in O(1) via the mmap hash index and decode its contiguous `anchors.data` slice."""
        keyIdx = self._probeKey(key)
        if keyIdx is None or self._idxMmap is None or self._dataMmap is None:
            return []
        ds, de = _TWO_U32_STRUCT.unpack_from(self._idxMmap, self._dataOffsetsBase + keyIdx * 4)
        return _decodeKeySlice(key, self._dataMmap[ds:de].decode("utf-8"))

    def decodeAll(self) -> defaultdict[str, list[t.Ref]]:
        """Decode every anchor entry from `anchors.data` in a single sequential pass."""
        if self._dataMmap is None:
            return defaultdict(list)
        return decodeAnchors(self._dataMmap[:].decode("utf-8"))


def _decodeKeySlice(key: str, rawSlice: str) -> list[t.Ref]:
    """Decode one or more contiguous entries for `key` from an `anchors.data` byte slice."""
    if "\r" in rawSlice:
        rawSlice = rawSlice.replace("\r\n", "\n")
    res: list[t.Ref] = []
    lines = rawSlice.split("\n")
    n = len(lines) - 1
    i = 0
    while i < n:
        j = i + MINIMUM_ENTRY_LINES
        while lines[j] != "-":
            j += 1
        res.append(
            Ref(
                text=key,
                displayText=lines[i + 1],
                type=lines[i + 2],
                spec=lines[i + 3],
                shortname=lines[i + 4],
                level=lines[i + 5],
                status=lines[i + 6],
                url=lines[i + 7],
                export=bool(lines[i + 8]),
                normative=bool(lines[i + 9]),
                for_=lines[i + MINIMUM_ENTRY_LINES : j],
            ),
        )
        i = j + 1
    return res


def decodeAnchors(linesIter: t.Iterator[str] | str) -> defaultdict[str, list[t.Ref]]:
    """Decode an entire anchor data file into a mapping of {key: [Ref, ...]}."""
    anchors: defaultdict[str, list[t.Ref]] = defaultdict(list)
    if isinstance(linesIter, str):
        raw = linesIter
    else:
        read = getattr(linesIter, "read", None)
        raw = read() if callable(read) else "".join(linesIter)
    if not raw:
        return anchors
    if "\r" in raw:
        raw = raw.replace("\r\n", "\n")
    lines = raw.split("\n")
    n = len(lines) - 1
    i = 0
    while i < n:
        aText = lines[i]
        displayText = lines[i + 1]
        j = i + MINIMUM_ENTRY_LINES
        while lines[j] != "-":
            j += 1
        for_ = lines[i + MINIMUM_ENTRY_LINES : j]
        nxt = j + 1
        anchors[aText].append(
            Ref(
                text=aText,
                displayText=displayText,
                type=lines[i + 2],
                spec=lines[i + 3],
                shortname=lines[i + 4],
                level=lines[i + 5],
                status=lines[i + 6],
                url=lines[i + 7],
                export=bool(lines[i + 8]),
                normative=bool(lines[i + 9]),
                for_=for_,
            ),
        )
        i = nxt
    return anchors


def writeIndexedAnchors(anchorsByKey: t.Mapping[str, list[str]], dataPath: str, idxPath: str) -> IndexBuildCounts:
    """
    Write grouped anchor entries to a single `anchors.data` file and its companion
    precomputed hash index `anchors.data.idx`.

    Each value in `anchorsByKey` is a list of complete formatted entry blocks (ending with `-\\n`).
    Returns `IndexBuildCounts(numKeys, numEntries)`.
    """
    # Sort by UTF-8 bytes so the output order is deterministic and locale-independent across platforms.
    sortedKeys = sorted(anchorsByKey.keys(), key=lambda s: s.encode("utf-8"))
    numKeys = len(sortedKeys)
    numEntries = 0

    dataOffsets: list[int] = []
    keyOffsets: list[int] = []
    keyChunks: list[bytes] = []
    dataPos = 0
    keyPos = 0

    with open(dataPath, "wb") as df:
        for key in sortedKeys:
            entries = anchorsByKey[key]
            numEntries += len(entries)
            dataOffsets.append(dataPos)
            keyBytes = key.encode("utf-8")
            keyOffsets.append(keyPos)
            keyChunks.append(keyBytes)
            keyPos += len(keyBytes)
            payload = "".join(entries).encode("utf-8")
            df.write(payload)
            dataPos += len(payload)
    dataOffsets.append(dataPos)
    keyOffsets.append(keyPos)

    dataMtimeNs = os.stat(dataPath).st_mtime_ns
    tableSize, hashTable = _buildHashTable(keyChunks)
    _writeAnchorIndexFile(
        idxPath,
        numKeys=numKeys,
        tableSize=tableSize,
        hashTable=hashTable,
        dataOffsets=dataOffsets,
        keyOffsets=keyOffsets,
        keyChunks=keyChunks,
        minMtimeNs=dataMtimeNs,
    )

    return IndexBuildCounts(numKeys, numEntries)


def buildAnchorIndex(dataPath: str, idxPath: str) -> IndexBuildCounts:
    """
    Build a precomputed `BSAI` v1 binary hash index (`idxPath`) for an existing
    single-file grouped `anchors.data` file (`dataPath`).

    All entries for a given key must appear contiguously in `dataPath`.
    Returns `IndexBuildCounts(numKeys, numEntries)`.
    """
    with open(dataPath, "rb") as df:
        dataMtimeNs = os.fstat(df.fileno()).st_mtime_ns
        raw = df.read()

    dataOffsets: list[int] = []
    keyOffsets: list[int] = []
    keyChunks: list[bytes] = []
    seenKeys: set[bytes] = set()
    prevKey: bytes | None = None
    keyPos = 0
    numEntries = 0
    pos = 0
    n = len(raw)
    find = raw.find
    hasCr = b"\r\n" in raw

    while pos < n:
        nl = find(b"\n", pos)
        if nl == -1:
            msg = f"Malformed anchor entry in {dataPath} at byte {pos}: missing newline"
            raise ValueError(msg)
        keyEnd = nl - 1 if hasCr and nl > pos and raw[nl - 1] == _CR_BYTE else nl
        keyBytes = raw[pos:keyEnd]
        if keyBytes != prevKey:
            if keyBytes in seenKeys:
                msg = f"Non-contiguous anchor key {keyBytes!r} in {dataPath} at byte {pos}"
                raise ValueError(msg)
            seenKeys.add(keyBytes)
            dataOffsets.append(pos)
            keyOffsets.append(keyPos)
            keyChunks.append(keyBytes)
            keyPos += len(keyBytes)
            prevKey = keyBytes

        p = nl
        for _ in range(MINIMUM_ENTRY_LINES - 1):
            p = find(b"\n", p + 1)
            if p == -1:
                msg = f"Truncated anchor entry in {dataPath} at byte {pos}"
                raise ValueError(msg)
        if not hasCr:
            sep = find(b"\n-\n", p)
            if sep == -1:
                msg = f"Missing '-' terminator in {dataPath} at byte {pos}"
                raise ValueError(msg)
            pos = sep + 3
        else:
            lineStart = p + 1
            while True:
                lineEnd = find(b"\n", lineStart)
                if lineEnd == -1:
                    msg = f"Missing '-' terminator in {dataPath} at byte {pos}"
                    raise ValueError(msg)
                strippedEnd = lineEnd - 1 if lineEnd > lineStart and raw[lineEnd - 1] == _CR_BYTE else lineEnd
                if raw[lineStart:strippedEnd] == b"-":
                    pos = lineEnd + 1
                    break
                lineStart = lineEnd + 1
        numEntries += 1

    dataOffsets.append(n)
    keyOffsets.append(keyPos)
    numKeys = len(keyChunks)
    tableSize, hashTable = _buildHashTable(keyChunks)
    _writeAnchorIndexFile(
        idxPath,
        numKeys=numKeys,
        tableSize=tableSize,
        hashTable=hashTable,
        dataOffsets=dataOffsets,
        keyOffsets=keyOffsets,
        keyChunks=keyChunks,
        minMtimeNs=dataMtimeNs,
    )

    return IndexBuildCounts(numKeys, numEntries)


def mergeAnchorDirToIndexed(anchorsDir: str, dataPath: str, idxPath: str) -> IndexBuildCounts:
    """Merge legacy `anchors-*.data` files in `anchorsDir` into indexed `anchors.data` + `anchors.data.idx`."""
    anchorsByKey: defaultdict[str, list[str]] = defaultdict(list)
    for filename in sorted(os.listdir(anchorsDir)):
        if not filename.startswith("anchors-") or not filename.endswith(".data"):
            continue
        with open(os.path.join(anchorsDir, filename), encoding="utf-8") as fh:
            raw = fh.read()
        if not raw:
            continue
        lines = raw.split("\n")
        n = len(lines) - 1
        i = 0
        while i < n:
            key = lines[i]
            j = i + MINIMUM_ENTRY_LINES
            while lines[j] != "-":
                j += 1
            anchorsByKey[key].append("\n".join(lines[i : j + 1]) + "\n")
            i = j + 1
    return writeIndexedAnchors(anchorsByKey, dataPath, idxPath)


class IndexedJsonStore(_MmapIndexBase):
    """
    O(1) memory-mapped reader for a top-level JSON object file (e.g. `fors.json`,
    `methods.json`) paired with a precomputed binary hash index (`*.idx`).

    Index layout (little-endian):
      - Header (20 bytes): magic `b"BSJI"`, version `uint32` (1), `numKeys` `uint32`,
        `tableSize` `uint32` (power of 2), `dataSize` `uint32` (expected byte length of JSON file)
      - `hashTable`: `tableSize` x `uint32` key indices (`0xFFFFFFFF` = empty slot)
      - `valueSpans`: `numKeys` x `(uint32 start, uint32 end)` byte spans into the JSON file
      - `keyOffsets`: `(numKeys + 1)` x `uint32` byte offsets into `keyBlob`
      - `keyBlob`: concatenated UTF-8 bytes of all `numKeys` unique keys
    """

    _MAGIC = JSON_INDEX_MAGIC
    _VERSION = JSON_INDEX_VERSION
    _HEADER_SIZE = _JSON_HEADER_STRUCT.size
    _LABEL = "JSON"

    __slots__ = ["_valueSpansBase"]

    def __init__(self, jsonPath: str, idxPath: str, *, checkMtime: bool = True) -> None:
        super().__init__()
        try:
            idxMmap = self._openIdxMmap(idxPath)
            magic, version, numKeys, tableSize, expectedDataSize = _JSON_HEADER_STRUCT.unpack_from(idxMmap, 0)
            self._valueSpansBase = self._initKeyTable(
                idxPath,
                idxMmap=idxMmap,
                magic=magic,
                version=version,
                numKeys=numKeys,
                tableSize=tableSize,
                payloadTableBytes=numKeys * 8,
            )
            self._openDataMmap(jsonPath, expectedDataSize, checkMtime=checkMtime)
        except Exception:
            self.close()
            raise

    def get(self, key: str, default: t.Any = None) -> t.Any:
        """Look up `key` in O(1) and JSON-decode only its value slice."""
        keyIdx = self._probeKey(key)
        if keyIdx is None or self._idxMmap is None or self._dataMmap is None:
            return default
        ds, de = _TWO_U32_STRUCT.unpack_from(self._idxMmap, self._valueSpansBase + keyIdx * 8)
        return json.loads(self._dataMmap[ds:de])


def buildJsonObjectIndex(jsonPath: str, idxPath: str) -> int:
    """
    Build a precomputed `BSJI` v1 binary hash index (`idxPath`) for a top-level JSON object file (`jsonPath`).

    Returns the number of indexed unique keys.
    """
    with open(jsonPath, "rb") as fh:
        dataMtimeNs = os.fstat(fh.fileno()).st_mtime_ns
        rawBytes = fh.read()
    text = rawBytes.decode("utf-8")
    n = len(text)
    decoder = json.JSONDecoder()
    ws = " \t\r\n"

    pos = 0
    while pos < n and text[pos] in ws:
        pos += 1
    if pos >= n or text[pos] != "{":
        msg = f"Expected top-level JSON object in {jsonPath}"
        raise ValueError(msg)
    pos += 1

    spansByKey: dict[bytes, tuple[int, int]] = {}
    bytePos = 0
    lastChar = 0

    # `JSONDecoder.raw_decode()` reports Unicode code-point offsets into `text`, whereas
    # `IndexedJsonStore` slices UTF-8 bytes from the mmap; track a monotonic cursor so
    # converting offsets across the file stays O(n) total.
    def toByteOffset(charPos: int) -> int:
        nonlocal bytePos, lastChar
        if charPos != lastChar:
            bytePos += len(text[lastChar:charPos].encode("utf-8"))
            lastChar = charPos
        return bytePos

    while True:
        while pos < n and text[pos] in ws:
            pos += 1
        if pos < n and text[pos] == "}":
            break
        key, pos = decoder.raw_decode(text, pos)
        if not isinstance(key, str):
            msg = f"Expected string key in JSON object {jsonPath} at char {pos}"
            raise ValueError(msg)
        while pos < n and text[pos] in ws:
            pos += 1
        if pos >= n or text[pos] != ":":
            msg = f"Expected ':' after key {key!r} in {jsonPath}"
            raise ValueError(msg)
        pos += 1
        while pos < n and text[pos] in ws:
            pos += 1
        valStartChar = pos
        _, valEndChar = decoder.raw_decode(text, pos)
        spansByKey[key.encode("utf-8")] = (toByteOffset(valStartChar), toByteOffset(valEndChar))
        pos = valEndChar
        while pos < n and text[pos] in ws:
            pos += 1
        if pos < n and text[pos] == ",":
            pos += 1
        elif pos < n and text[pos] == "}":
            break
        else:
            msg = f"Unexpected token in JSON object {jsonPath} at char {pos}"
            raise ValueError(msg)

    sortedItems = sorted(spansByKey.items())
    numKeys = len(sortedItems)
    keyChunks: list[bytes] = []
    keyOffsets: list[int] = []
    valueSpans: list[int] = []
    keyPos = 0
    for keyBytes, (vs, ve) in sortedItems:
        keyOffsets.append(keyPos)
        keyChunks.append(keyBytes)
        keyPos += len(keyBytes)
        valueSpans.append(vs)
        valueSpans.append(ve)
    keyOffsets.append(keyPos)

    tableSize, hashTable = _buildHashTable(keyChunks)

    def _writeJsonIdx(idxf: t.BinaryIO) -> None:
        idxf.write(_JSON_HEADER_STRUCT.pack(JSON_INDEX_MAGIC, JSON_INDEX_VERSION, numKeys, tableSize, len(rawBytes)))
        idxf.write(struct.pack(f"<{tableSize}I", *hashTable))
        if valueSpans:
            idxf.write(struct.pack(f"<{numKeys * 2}I", *valueSpans))
        idxf.write(struct.pack(f"<{numKeys + 1}I", *keyOffsets))
        idxf.write(b"".join(keyChunks))

    _writeAtomicBinary(idxPath, _writeJsonIdx, minMtimeNs=dataMtimeNs)

    return numKeys
