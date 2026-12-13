import re
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
ZIPSTREAM = REPO_ROOT / "cps" / "static" / "js" / "compress" / "zipstream.js"
KTHOOM = REPO_ROOT / "cps" / "static" / "js" / "kthoom.js"


class ZipStreamingStaticTest(unittest.TestCase):
    def test_zipstream_reports_whether_entries_need_decompression(self):
        source = ZIPSTREAM.read_text(encoding="utf-8")

        self.assertIn("requiresDecompressionStream", source)
        self.assertRegex(
            source,
            re.compile(r"entries\.some\([^)]*compMethod\s*===\s*DEF_COMP", re.DOTALL),
        )

    def test_kthoom_does_not_require_decompression_stream_before_opening_zipstream(self):
        source = KTHOOM.read_text(encoding="utf-8")

        self.assertNotIn(
            "typeof ZipStream !== 'undefined' && typeof DecompressionStream !== 'undefined'",
            source,
        )
        self.assertIn("streamed.requiresDecompressionStream", source)

    def test_kthoom_uses_imagebitmap_for_archive_image_decode(self):
        source = KTHOOM.read_text(encoding="utf-8")

        self.assertIn("function canUseImageBitmap", source)
        renderer = KTHOOM.with_name("kthoom-renderer.js").read_text(encoding="utf-8")
        queue = KTHOOM.with_name("kthoom-pages.js").read_text(encoding="utf-8")
        self.assertIn("createImageBitmap(imageFile.blob)", renderer)
        self.assertIn("comicRenderer.render(job, file)", queue)
        self.assertIn("renderThumbnailFromImageFile(file, index", queue)
        self.assertIn("var thumbnailReady = []", source)
        self.assertIn("!thumbnailReady[index]", queue)
        self.assertNotIn("generateAllThumbs", source)

    def test_stored_zipstream_reads_without_decompression_stream(self):
        with tempfile.TemporaryDirectory(prefix="zipstream-stored-") as tmpdir:
            archive = Path(tmpdir) / "stored.cbz"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("001.avif", b"stored-avif-bytes", compress_type=zipfile.ZIP_STORED)

            node_script = r"""
const fs = require('fs');
const vm = require('vm');
const zipstreamPath = process.argv[1];
const archivePath = process.argv[2];
const archive = fs.readFileSync(archivePath);

function toArrayBuffer(buf) {
  return buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength);
}

async function fakeFetch(url, options) {
  const range = options && options.headers && options.headers.Range;
  let start = 0;
  let end = archive.length - 1;
  if (range) {
    const suffix = range.match(/^bytes=-(\d+)$/);
    const explicit = range.match(/^bytes=(\d+)-(\d+)$/);
    if (suffix) {
      const wanted = parseInt(suffix[1], 10);
      start = Math.max(0, archive.length - wanted);
    } else if (explicit) {
      start = parseInt(explicit[1], 10);
      end = Math.min(archive.length - 1, parseInt(explicit[2], 10));
    }
  }
  const body = archive.subarray(start, end + 1);
  return {
    status: 206,
    headers: {
      get(name) {
        if (name.toLowerCase() === 'content-range') return `bytes ${start}-${end}/${archive.length}`;
        if (name.toLowerCase() === 'content-length') return String(body.length);
        return null;
      }
    },
    async arrayBuffer() {
      return toArrayBuffer(body);
    }
  };
}

const context = {
  console,
  fetch: fakeFetch,
  TextDecoder,
  Uint8Array,
  DataView,
  window: {}
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(zipstreamPath, 'utf8'), context);

(async () => {
  const streamed = await context.window.ZipStream.open('archive.cbz');
  if (!streamed || streamed.requiresDecompressionStream) {
    throw new Error('stored archive should not require DecompressionStream');
  }
  const data = await new Promise((resolve, reject) => {
    streamed.entries[0].readData((ab, err) => err ? reject(err) : resolve(Buffer.from(ab)));
  });
  if (data.toString() !== 'stored-avif-bytes') {
    throw new Error('unexpected stored data: ' + data.toString());
  }
})().catch((err) => {
  console.error(err && err.stack ? err.stack : err);
  process.exit(1);
});
"""
            result = subprocess.run(
                ["node", "-e", node_script, str(ZIPSTREAM), str(archive)],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_deflated_zipstream_reports_decompression_requirement(self):
        with tempfile.TemporaryDirectory(prefix="zipstream-deflated-") as tmpdir:
            archive = Path(tmpdir) / "deflated.cbz"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("001.avif", b"deflated-avif-bytes", compress_type=zipfile.ZIP_DEFLATED)

            node_script = r"""
const fs = require('fs');
const vm = require('vm');
const zipstreamPath = process.argv[1];
const archivePath = process.argv[2];
const archive = fs.readFileSync(archivePath);

function toArrayBuffer(buf) {
  return buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength);
}

async function fakeFetch(url, options) {
  const range = options && options.headers && options.headers.Range;
  let start = 0;
  let end = archive.length - 1;
  if (range) {
    const suffix = range.match(/^bytes=-(\d+)$/);
    const explicit = range.match(/^bytes=(\d+)-(\d+)$/);
    if (suffix) {
      const wanted = parseInt(suffix[1], 10);
      start = Math.max(0, archive.length - wanted);
    } else if (explicit) {
      start = parseInt(explicit[1], 10);
      end = Math.min(archive.length - 1, parseInt(explicit[2], 10));
    }
  }
  const body = archive.subarray(start, end + 1);
  return {
    status: 206,
    headers: {
      get(name) {
        if (name.toLowerCase() === 'content-range') return `bytes ${start}-${end}/${archive.length}`;
        if (name.toLowerCase() === 'content-length') return String(body.length);
        return null;
      }
    },
    async arrayBuffer() {
      return toArrayBuffer(body);
    }
  };
}

const context = {
  console,
  fetch: fakeFetch,
  TextDecoder,
  Uint8Array,
  DataView,
  window: {}
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(zipstreamPath, 'utf8'), context);

(async () => {
  const streamed = await context.window.ZipStream.open('archive.cbz');
  if (!streamed || !streamed.requiresDecompressionStream) {
    throw new Error('deflated archive should require DecompressionStream');
  }
})().catch((err) => {
  console.error(err && err.stack ? err.stack : err);
  process.exit(1);
});
"""
            result = subprocess.run(
                ["node", "-e", node_script, str(ZIPSTREAM), str(archive)],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
