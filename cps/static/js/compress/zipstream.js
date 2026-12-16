"use strict";

// Minimal ZIP streaming reader using HTTP Range.
// Stored entries do not need DecompressionStream; deflated entries use it when available.

(function () {
  const SIG_EOCD = 0x06054b50;      // End of Central Directory
  const SIG_CEN = 0x02014b50;       // Central directory file header
  const SIG_LOC = 0x04034b50;       // Local file header
  const SIG_ZIP64_EOCD = 0x06064b50;     // ZIP64 EOCD record
  const DEF_COMP = 8;
  const STORED = 0;

  let progressCb = null;

  function checkAbort(signal) {
    if (signal && signal.aborted) throw signal.reason || new DOMException("Cancelled", "AbortError");
  }

  // A negative start requests a suffix. Scope the fallback to this open archive:
  // servers without range support should only transfer the book once.
  async function fetchRange(source, start, endExclusive, signal, priority = "auto") {
    checkAbort(signal);
    if (!source.full) {
      const range = start < 0 ? `bytes=${start}` : `bytes=${start}-${endExclusive - 1}`;
      let res = await fetch(source.url, { headers: { Range: range }, signal, priority });
      if (res.status === 416) {
        checkAbort(signal);
        res = await fetch(source.url, { signal, priority });
      }
      let received;
      let bytes;
      if (res.status === 206) {
        const match = (res.headers.get("content-range") || "").match(/\/(\d+)$/);
        if (match) source.total = Number(match[1]);
        bytes = new Uint8Array(await res.arrayBuffer());
        received = bytes.byteLength;
      } else if (res.status === 200) {
        // Blob slices avoid keeping a large archive in the JS heap.
        if (res.blob && typeof Blob !== "undefined" && Blob.prototype.arrayBuffer) {
          source.full = await res.blob();
          received = source.full.size;
        } else {
          source.full = new Uint8Array(await res.arrayBuffer());
          received = source.full.byteLength;
        }
        source.total = received;
      } else {
        throw new Error("Range fetch failed: " + res.status);
      }
      checkAbort(signal);
      if (progressCb && source.total) {
        try { progressCb(received, source.total); } catch (_) { /* Optional progress observer. */ }
      }
      if (bytes) return bytes;
    }
    const part = source.full.slice(start, endExclusive);
    if (part instanceof Uint8Array) return part;
    const result = new Uint8Array(await part.arrayBuffer());
    checkAbort(signal);
    return result;
  }

  function findEOCD(u8) {
    // scan backwards for EOCD signature within buffer
    for (let i = u8.length - 22; i >= 0; i--) { // min EOCD size 22
      if (u8[i] === 0x50 && u8[i + 1] === 0x4b && u8[i + 2] === 0x05 && u8[i + 3] === 0x06) {
        return i;
      }
    }
    return -1;
  }

  function readEOCD(u8, off) {
    const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
    const diskNo = dv.getUint16(off + 4, true);
    const diskWithCd = dv.getUint16(off + 6, true);
    const entriesOnDisk = dv.getUint16(off + 8, true);
    const totalEntries = dv.getUint16(off + 10, true);
    const cdSize = dv.getUint32(off + 12, true);
    const cdOffset = dv.getUint32(off + 16, true);
    const commentLen = dv.getUint16(off + 20, true);
    return { diskNo, diskWithCd, entriesOnDisk, totalEntries, cdSize, cdOffset, commentLen };
  }

  function parseCentralDirectory(u8, cdOffset) {
    const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
    let off = 0;
    const entries = [];
    while (off + 46 <= u8.length) {
      const sig = dv.getUint32(off, true);
      if (sig !== SIG_CEN) break;
      const version = dv.getUint16(off + 4, true);
      const gpFlag = dv.getUint16(off + 8, true);
      const compMethod = dv.getUint16(off + 10, true);
      const lastModTime = dv.getUint16(off + 12, true);
      const lastModDate = dv.getUint16(off + 14, true);
      const crc32 = dv.getUint32(off + 16, true);
      let compSize = dv.getUint32(off + 20, true);
      let uncompSize = dv.getUint32(off + 24, true);
      const fnameLen = dv.getUint16(off + 28, true);
      const extraLen = dv.getUint16(off + 30, true);
      const commentLen = dv.getUint16(off + 32, true);
      const diskStart = dv.getUint16(off + 34, true);
      const intAttr = dv.getUint16(off + 36, true);
      const extAttr = dv.getUint32(off + 38, true);
      let relOffLocalHdr = dv.getUint32(off + 42, true);
      const nameBytes = u8.subarray(off + 46, off + 46 + fnameLen);
      const name = new TextDecoder("utf-8").decode(nameBytes);

      // Parse extra for ZIP64 sizes/offset if needed
      if (extraLen > 0 && (compSize === 0xFFFFFFFF || uncompSize === 0xFFFFFFFF || relOffLocalHdr === 0xFFFFFFFF)) {
        let eoff = off + 46 + fnameLen;
        const extraEnd = eoff + extraLen;
        while (eoff + 4 <= extraEnd) {
          const headerId = dv.getUint16(eoff, true); eoff += 2;
          const dataSize = dv.getUint16(eoff, true); eoff += 2;
          if (headerId === 0x0001) { // ZIP64 extended info
            let p = eoff;
            function readU64() {
              const lo = dv.getUint32(p, true), hi = dv.getUint32(p + 4, true); p += 8;
              const val = hi * 0x100000000 + lo;
              return val;
            }
            if (uncompSize === 0xFFFFFFFF && p + 8 <= eoff + dataSize) uncompSize = readU64();
            if (compSize === 0xFFFFFFFF && p + 8 <= eoff + dataSize) compSize = readU64();
            if (relOffLocalHdr === 0xFFFFFFFF && p + 8 <= eoff + dataSize) relOffLocalHdr = readU64();
            break;
          } else {
            eoff += dataSize;
          }
        }
      }

      entries.push({
        name, crc32,
        compMethod,
        compSize,
        uncompSize,
        relOffLocalHdr,
        gpFlag,
        cdOffset: cdOffset + off
      });
      off += 46 + fnameLen + extraLen + commentLen;
    }
    // Physical order can differ from directory order. Include non-images
    // when bounding the first read so it never extends into the next file.
    const physical = entries.slice().sort((a, b) => a.relOffLocalHdr - b.relOffLocalHdr);
    physical.forEach((entry, i) => {
      const end = i + 1 < physical.length ? physical[i + 1].relOffLocalHdr : cdOffset;
      const overhead = end - entry.relOffLocalHdr - entry.compSize;
      // Avoid speculative reads through large padding or uncertain offsets.
      if (Number.isSafeInteger(end) && end <= cdOffset && overhead >= 30 && overhead <= 4096) {
        entry.recordEnd = end;
      }
    });
    return entries;
  }

  function isImageName(name) {
    if (!name || name.endsWith('/')) return false;
    const lower = name.toLowerCase();
    // Exclude system/hidden artifacts from macOS and Windows
    if (lower.indexOf('__macosx/') === 0) return false;
    if (lower.endsWith('thumbs.db')) return false; // Windows thumbnail cache
    if (lower.endsWith('desktop.ini')) return false; // Windows folder config
    if (lower.split('/').some(seg => seg === '.ds_store')) return false; // macOS folder metadata
    if (lower.split('/').some(seg => seg.startsWith('._'))) return false; // AppleDouble resource forks
    return (
      lower.endsWith('.jpg') || lower.endsWith('.jpeg') ||
      lower.endsWith('.png') || lower.endsWith('.gif') ||
      lower.endsWith('.webp') || lower.endsWith('.avif') ||
      lower.endsWith('.svg')
    );
  }

  function readZip64Locator(u8) {
    // u8 is a slice containing the locator at some offset; return relative info
    const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
    // structure: sig(4), diskStart(4), zip64eocdRelOff(8), totalDisks(4)
    const diskStart = dv.getUint32(4, true);
    const relOff = dv.getUint32(8, true) + dv.getUint32(12, true) * 0x100000000;
    const totalDisks = dv.getUint32(16, true);
    return { diskStart, zip64eocdOffset: relOff, totalDisks };
  }

  function readZip64EOCD(u8) {
    const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
    // signature at 0, then size (8), then version fields… we only need CD size/offset and totals
    const sig = dv.getUint32(0, true);
    if (sig !== SIG_ZIP64_EOCD) throw new Error("Invalid ZIP64 EOCD");
    const size = Number(dv.getUint32(4, true) + dv.getUint32(8, true) * 0x100000000);
    // fields positions based on spec; CD size and offset at fixed positions
    // Offset of central directory (8) is at 48; size (8) at 40; total entries (8) at 32
    const totalEntries = Number(dv.getUint32(32, true) + dv.getUint32(36, true) * 0x100000000);
    const cdSize = Number(dv.getUint32(40, true) + dv.getUint32(44, true) * 0x100000000);
    const cdOffset = Number(dv.getUint32(48, true) + dv.getUint32(52, true) * 0x100000000);
    return { size, totalEntries, cdSize, cdOffset };
  }

  async function fetchLocalHeader(source, entry, signal, priority) {
    const start = entry.relOffLocalHdr;
    const end = !source.full && entry.recordEnd ? entry.recordEnd : start + 30;
    const head = await fetchRange(source, start, end, signal, priority);
    const dv = new DataView(head.buffer, head.byteOffset, head.byteLength);
    const sig = dv.getUint32(0, true);
    if (sig !== SIG_LOC) throw new Error("Invalid local header signature");
    const fnameLen = dv.getUint16(26, true);
    const extraLen = dv.getUint16(28, true);
    // Only the local header tells us where the payload starts. Directory
    // extras may differ and a data descriptor may follow the payload.
    const offset = 30 + fnameLen + extraLen;
    entry.dataStart = start + offset;
    if (offset + entry.compSize <= head.length) {
      return head.subarray(offset, offset + entry.compSize);
    }
    return null;
  }

  async function fetchEntryData(source, entry, signal, priority) {
    const { compSize, compMethod } = entry;
    const combined = typeof entry.dataStart !== "number" && await fetchLocalHeader(source, entry, signal, priority);
    const compBytes = combined || await fetchRange(source, entry.dataStart, entry.dataStart + compSize, signal, priority);
    checkAbort(signal);
    if (compBytes.byteLength !== compSize) throw new Error("Incomplete ZIP entry");

    if (compMethod === STORED) {
      return combined ? compBytes.slice().buffer : compBytes.buffer;
    }
    if (compMethod !== DEF_COMP) throw new Error("Unsupported compression method: " + compMethod);
    if (typeof DecompressionStream === "undefined") {
      throw new Error("DecompressionStream not supported");
    }

    const compressed = new Blob([compBytes]);
    function inflate(format) {
      const stream = compressed.stream().pipeThrough(new DecompressionStream(format), signal ? { signal } : {});
      return new Response(stream).arrayBuffer();
    }
    try {
      return await inflate("deflate-raw");
    } catch (e) {
      // Some Chrome builds may prefer 'deflate' wrapper; try it as fallback
      checkAbort(signal);
      return inflate("deflate");
    }
  }

  async function open(url, signal) {
    if (typeof fetch === "undefined") return null;

    // Fetch tail via suffix range to locate EOCD; works without HEAD
    const tailWanted = 65536 + 22;
    const source = { url, full: null, total: 0 };
    const tail = await fetchRange(source, -tailWanted, undefined, signal);
    const eocdOffInTail = findEOCD(tail);
    if (eocdOffInTail < 0) return null;
    const eocd = readEOCD(tail, eocdOffInTail);

    let cdOffset = eocd.cdOffset;
    let cdSize = eocd.cdSize;
    let totalEntries = eocd.totalEntries;

    // Detect ZIP64 by placeholder values and try to resolve via locator/ZIP64 EOCD
    if (totalEntries === 0xFFFF || cdSize === 0xFFFFFFFF || cdOffset === 0xFFFFFFFF) {
      // Search for ZIP64 locator within tail (should be just before EOCD typically)
      let locIndex = -1;
      for (let i = eocdOffInTail - 4; i >= 0; i--) {
        if (tail[i] === 0x50 && tail[i+1] === 0x4b && tail[i+2] === 0x06 && tail[i+3] === 0x07) { locIndex = i; break; }
      }
      if (locIndex >= 0) {
        const locator = readZip64Locator(tail.subarray(locIndex, locIndex + 20));
        // Fetch ZIP64 EOCD record
        const eocd64Head = await fetchRange(source, locator.zip64eocdOffset, locator.zip64eocdOffset + 56, signal);
        const eocd64 = readZip64EOCD(eocd64Head);
        cdOffset = eocd64.cdOffset;
        cdSize = eocd64.cdSize;
        totalEntries = eocd64.totalEntries;
      } else {
        // can't resolve ZIP64, fallback
        return null;
      }
    }

    // Most comic directories already fit inside the suffix response.
    const offsetInTail = cdOffset - (source.total - tail.length);
    const cd = source.total && offsetInTail >= 0 && offsetInTail + cdSize <= tail.length
      ? tail.subarray(offsetInTail, offsetInTail + cdSize)
      : await fetchRange(source, cdOffset, cdOffset + cdSize, signal);
    const allEntries = parseCentralDirectory(cd, cdOffset);
    const entries = allEntries.filter(e => isImageName(e.name));
    const requiresDecompressionStream = entries.some(e => e.compMethod === DEF_COMP);

    // Wrap entries with async readData(cb)
    const wrapped = entries.map((e) => ({
      name: e.name,
      is_file: true,
      comp_method: e.compMethod,
      size_compressed: e.compSize >>> 0,
      size_uncompressed: e.uncompSize >>> 0,
      _raw: e,
      readData: function (cb, signal, priority) {
        // async; mirror existing API with cb(ab, err)
        fetchEntryData(source, e, signal, priority).then((ab) => {
          checkAbort(signal);
          return ab;
        }).then(
          (ab) => cb(ab, null),
          (err) => cb(null, err)
        );
      }
    }));

    return { entries: wrapped, requiresDecompressionStream };
  }

  // Export
  if (typeof window !== "undefined") {
    window.ZipStream = { open, onProgress: function (cb) { progressCb = cb; } };
  } else if (typeof self !== "undefined") {
    self.ZipStream = { open, onProgress: function (cb) { progressCb = cb; } };
  }
})();
