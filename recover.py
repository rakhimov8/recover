#!/usr/bin/env python3
"""recover: find and rebuild deleted plain-text files from a raw disk,
even when the file system has lost track of them and they are fragmented.

How it works
  1. SCAN   - read the disk (or a disk image) cluster by cluster, read-only.
              A cluster is a "seed" when it contains one of your keywords or
              enough matches of your pattern. Around every seed the tool also
              takes the neighbouring clusters that still look like text, because
              a file is usually stored in short contiguous pieces (extents).
  2. BUILD  - deleted files often leave several copies on disk (older versions,
              temp files, autosaves). Pieces from different copies overlap, so
              the tool glues them together by their overlapping text, drops
              duplicates and writes the longest reconstructions it can.

Only plain text survives this way (txt, csv, json, log, source code ...).
Compressed formats (docx, xlsx, zip, jpg, png, pdf streams) cannot be rebuilt
from loose clusters.

Standard library only. Python 3.8+.
"""

import argparse
import hashlib
import os
import re
import struct
import sys
import time

__version__ = "0.1.0"

FRAG_MAGIC = b"TXRFRAG1"
GB = 1 << 30
MB = 1 << 20

# Control bytes that never appear in normal text (tab, LF, FF, CR and ESC are allowed).
_CTRL = bytes(b for b in range(32) if b not in (9, 10, 12, 13, 27)) + b"\x7f"


# --------------------------------------------------------------------------- helpers

def log(msg=""):
    print(msg, flush=True)


def human(n):
    for unit, size in (("GB", GB), ("MB", MB), ("KB", 1024)):
        if n >= size:
            return "%.1f %s" % (n / size, unit)
    return "%d B" % n


def cluster_text(cl, min_tail):
    """Classify one cluster.

    Returns (text_bytes, is_full):
      text_bytes - the text part of the cluster, or None if it is not text
      is_full    - True when the whole cluster is text (the file may continue);
                   False when text is followed only by zero bytes, which is how
                   the last cluster of a file looks.
    """
    z = cl.find(b"\0")
    if z == -1:
        body, full = cl, True
    else:
        if z < min_tail or cl.count(b"\0", z) != len(cl) - z:
            return None, False
        body, full = cl[:z], False
    bad = len(body) - len(body.translate(None, _CTRL))
    if bad * 100 > len(body):  # more than 1% control bytes -> binary
        return None, False
    return body, full


def is_admin():
    if os.name != "nt":
        return hasattr(os, "geteuid") and os.geteuid() == 0
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def resolve_source(src):
    """'C', 'C:' or 'C:\\' -> raw volume path on Windows. Anything else is a path."""
    s = src.strip()
    if os.name == "nt" and re.fullmatch(r"[A-Za-z]:?\\?", s):
        letter = s[0].upper()
        return "\\\\.\\%s:" % letter, letter
    return s, None


def device_size(f, path):
    if os.name == "nt" and path.startswith("\\\\.\\"):
        try:
            import ctypes
            import msvcrt
            from ctypes import wintypes
            handle = msvcrt.get_osfhandle(f.fileno())
            size = ctypes.c_longlong(0)
            ret = wintypes.DWORD(0)
            IOCTL_DISK_GET_LENGTH_INFO = 0x7405C
            ok = ctypes.windll.kernel32.DeviceIoControl(
                wintypes.HANDLE(handle), IOCTL_DISK_GET_LENGTH_INFO, None, 0,
                ctypes.byref(size), 8, ctypes.byref(ret), None)
            if ok:
                return size.value
        except Exception:
            pass
        return 0
    try:
        f.seek(0, 2)
        n = f.tell()
        f.seek(0)
        return n
    except OSError:
        return 0


# --------------------------------------------------------------------------- scan

class Seeder:
    """Finds seed clusters inside a buffer."""

    def __init__(self, keywords, pattern, min_count, ignore_case, cl):
        self.cl = cl
        self.ignore_case = ignore_case
        kws = []
        for k in keywords:
            b = k.encode("utf-8")
            if b:
                kws.append(b.lower() if ignore_case else b)
        self.keywords = sorted(set(kws))
        flags = re.IGNORECASE if ignore_case else 0
        self.pattern = re.compile(pattern.encode("utf-8"), flags) if pattern else None
        self.min_count = max(1, min_count)

    def seeds(self, buf):
        cl = self.cl
        found = set()
        if self.keywords:
            hay = buf.lower() if self.ignore_case else buf
            for kw in self.keywords:
                pos = hay.find(kw)
                while pos != -1:
                    c = pos // cl
                    found.add(c)
                    pos = hay.find(kw, (c + 1) * cl)
        if self.pattern is not None:
            counts = {}
            for m in self.pattern.finditer(buf):
                c = m.start() // cl
                counts[c] = counts.get(c, 0) + 1
            found.update(c for c, n in counts.items() if n >= self.min_count)
        return sorted(found)


def scan(source, out_dir, seeder, cl=4096, chunk_mb=64, max_run=64, min_tail=16,
         max_frag_mb=512, start=0, length=0):
    path, _ = resolve_source(source)
    os.makedirs(out_dir, exist_ok=True)
    frag_path = os.path.join(out_dir, "fragments.bin")

    try:
        f = open(path, "rb", buffering=0)
    except PermissionError:
        raise SystemExit("Cannot open %s: permission denied. Run the terminal as "
                         "Administrator (Windows) or with sudo (Linux/macOS)." % path)
    except OSError as e:
        raise SystemExit("Cannot open %s: %s" % (path, e))

    total = device_size(f, path)
    end_limit = start + length if length else total
    chunk = max(cl, (chunk_mb * MB) // cl * cl)
    if start % cl:
        raise SystemExit("--start must be a multiple of the cluster size (%d)" % cl)
    if start:
        f.seek(start)

    log("Source : %s (%s)" % (path, human(total) if total else "size unknown"))
    log("Output : %s" % os.path.abspath(out_dir))
    log("Reading only. Nothing is written to the source.")
    log("")

    carry, carry_off = b"", start
    pos = start
    emitted_upto = 0
    seeds_total = runs = frag_bytes = errors = 0
    t0 = last = time.time()
    shown = start
    max_frag = max_frag_mb * MB
    stopped_by_cap = False

    with open(frag_path, "wb") as out:
        out.write(FRAG_MAGIC + struct.pack("<I", cl))
        while True:
            want = min(chunk, end_limit - pos) if end_limit else chunk
            if want <= 0:
                data = b""
            else:
                try:
                    data = f.read(want)
                    errors = 0
                except OSError as e:
                    errors += 1
                    log("  read error at %s: %s - skipping %s" % (human(pos), e, human(want)))
                    if errors > 50 or (end_limit and pos + want >= end_limit):
                        data = b""
                    else:
                        pos += want
                        try:
                            f.seek(pos)
                        except OSError:
                            break
                        carry, carry_off = b"", pos
                        emitted_upto = max(emitted_upto, pos)
                        continue
            final = len(data) < want or not data

            buf = carry + data if carry else data
            base = carry_off
            pos += len(data)
            ncl = len(buf) // cl
            # Keep room after the last processed seed so a piece is never cut
            # by the end of the buffer (a piece can grow up to 2*max_run clusters).
            safe_end = ncl if final else max(0, ncl - 2 * max_run)

            for c in seeder.seeds(buf[:ncl * cl]):
                if c >= safe_end:
                    break
                if base + c * cl < emitted_upto:
                    continue
                body, full = cluster_text(buf[c * cl:(c + 1) * cl], min_tail)
                if body is None:
                    continue
                seeds_total += 1
                lo = max(0, (emitted_upto - base) // cl)
                s = c
                while s - 1 >= lo and c - s < max_run:
                    b, fl = cluster_text(buf[(s - 1) * cl:s * cl], min_tail)
                    if b is None or not fl:
                        break
                    s -= 1
                parts = [buf[i * cl:(i + 1) * cl] for i in range(s, c)] + [body]
                e = c
                while full and e + 1 < ncl and e - s + 1 < max_run * 2:
                    b, fl = cluster_text(buf[(e + 1) * cl:(e + 2) * cl], min_tail)
                    if b is None:
                        break
                    parts.append(b)
                    full = fl
                    e += 1
                blob = b"".join(parts)
                out.write(struct.pack("<QI", base + s * cl, len(blob)))
                out.write(blob)
                runs += 1
                frag_bytes += len(blob)
                emitted_upto = base + (e + 1) * cl
                if frag_bytes > max_frag:
                    stopped_by_cap = True
                    break

            if stopped_by_cap or final:
                break
            keep = max(0, safe_end - max_run) * cl
            carry, carry_off = buf[keep:], base + keep

            now = time.time()
            if pos - shown >= 4 * GB or now - last >= 30:
                shown, last = pos, now
                speed = (pos - start) / max(1e-6, now - t0)
                eta = ""
                if end_limit:
                    eta = ", ~%d min left" % ((end_limit - pos) / max(1, speed) / 60 + 0.5)
                log("  %s read, %d pieces found (%s/s%s)" % (human(pos - start), runs,
                                                               human(speed), eta))
    f.close()

    secs = time.time() - t0
    log("")
    log("Scan finished in %d min: %s read, %d seed clusters, %d pieces (%s)." % (
        secs // 60, human(pos - start), seeds_total, runs, human(frag_bytes)))
    if stopped_by_cap:
        log("Stopped early: pieces reached --max-mb %d. Use more specific keywords "
            "or raise --max-mb." % max_frag_mb)
    return frag_path


# --------------------------------------------------------------------------- build

def load_fragments(frag_path):
    frags = []
    with open(frag_path, "rb") as f:
        head = f.read(len(FRAG_MAGIC) + 4)
        if head[:len(FRAG_MAGIC)] != FRAG_MAGIC:
            raise SystemExit("%s is not a recover fragments file" % frag_path)
        while True:
            h = f.read(12)
            if len(h) < 12:
                break
            off, n = struct.unpack("<QI", h)
            data = f.read(n)
            if len(data) < n:
                break
            frags.append((off, data))
    return frags


class _DSU:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def build(frags, min_overlap=64, cl=4096, full_search_mb=96):
    """Glue overlapping pieces into the longest texts possible.

    Returns a list of (text_bytes, [disk offsets of the pieces used]).
    """
    by_hash = {}
    for off, data in frags:
        if len(data) < 1:
            continue
        k = hashlib.blake2b(data, digest_size=16).digest()
        if k in by_hash:
            by_hash[k][1].append(off)
        else:
            by_hash[k] = (data, [off])
    items = sorted(by_hash.values(), key=lambda x: -len(x[0]))
    texts = [d for d, _ in items]
    offsets = [o for _, o in items]
    n = len(texts)
    K = min_overlap

    index = {}
    for i, t in enumerate(texts):
        if len(t) >= K:
            index.setdefault(t[:K], []).append(i)

    total = sum(len(t) for t in texts)
    full = total <= full_search_mb * MB
    alive = [True] * n
    edges = []
    for a in range(n):
        if not alive[a]:
            continue
        A = texts[a]
        la = len(A)
        if la < K:
            continue
        if full:
            positions = range(0, la - K + 1)
        else:
            # Large inputs: only try cluster-aligned positions and line starts.
            ps = set(range(0, la - K + 1, cl))
            p = A.find(b"\n")
            while p != -1 and p + 1 <= la - K:
                ps.add(p + 1)
                p = A.find(b"\n", p + 1)
            positions = sorted(ps)
        get = index.get
        for p in positions:
            ids = get(A[p:p + K])
            if not ids:
                continue
            for b in ids:
                if b == a or not alive[b]:
                    continue
                B = texts[b]
                L = la - p
                if len(B) <= L:
                    if A[p:p + len(B)] == B:
                        alive[b] = False
                        offsets[a].extend(offsets[b])
                elif p > 0 and B[:L] == A[p:]:
                    edges.append((L, a, b))

    edges = [e for e in edges if alive[e[1]] and alive[e[2]]]
    edges.sort(key=lambda e: -e[0])
    succ, pred = {}, {}
    dsu = _DSU(n)
    for L, a, b in edges:
        if a in succ or b in pred or dsu.find(a) == dsu.find(b):
            continue
        succ[a] = (b, L)
        pred[b] = a
        dsu.union(a, b)

    results = []
    for a in range(n):
        if not alive[a] or a in pred:
            continue
        parts = [texts[a]]
        used = list(offsets[a])
        cur = a
        while cur in succ:
            b, L = succ[cur]
            parts.append(texts[b][L:])
            used.extend(offsets[b])
            cur = b
        results.append((b"".join(parts), sorted(set(used))))
    results.sort(key=lambda r: -len(r[0]))

    # Drop small results that are fully contained in a bigger one.
    if len(results) > 1 and sum(len(r[0]) for r in results) <= 32 * MB and len(results) <= 5000:
        kept = []
        for text, offs in results:
            if any(text in k[0] for k in kept):
                continue
            kept.append((text, offs))
        results = kept
    return results


def write_results(results, out_dir, keywords, ignore_case, min_bytes=1):
    rec_dir = os.path.join(out_dir, "recovered")
    os.makedirs(rec_dir, exist_ok=True)
    for old in os.listdir(rec_dir):
        if old.endswith(".txt"):
            os.remove(os.path.join(rec_dir, old))
    kws = [k.encode("utf-8") for k in keywords if k]
    if ignore_case:
        kws = [k.lower() for k in kws]

    rows = []
    num = 0
    for text, offs in results:
        if len(text) < min_bytes:
            continue
        num += 1
        name = "%04d.txt" % num
        with open(os.path.join(rec_dir, name), "wb") as f:
            f.write(text)
        hay = text.lower() if ignore_case else text
        hits = sum(hay.count(k) for k in kws)
        rows.append((name, len(text), text.count(b"\n") + 1, hits, len(offs),
                     "0x%x" % offs[0] if offs else ""))

    with open(os.path.join(out_dir, "report.csv"), "w", encoding="utf-8") as f:
        f.write("file,bytes,lines,keyword_hits,pieces,first_disk_offset\n")
        for r in rows:
            f.write("%s,%d,%d,%d,%d,%s\n" % r)
    return rows


def summarize(rows, out_dir):
    log("")
    if not rows:
        log("Nothing recovered. Try other keywords, a --pattern, or --min-overlap 32.")
        return
    log("Recovered %d text(s) into %s" % (len(rows), os.path.join(out_dir, "recovered")))
    log("Largest:")
    for name, size, lines, hits, pieces, _ in rows[:10]:
        log("  %s  %10s  %7d lines  %5d keyword hits  %4d pieces" % (
            name, human(size), lines, hits, pieces))
    log("Full list: %s" % os.path.join(out_dir, "report.csv"))


# --------------------------------------------------------------------------- cli

def same_volume(src_letter, out_dir):
    if not src_letter:
        return False
    drive = os.path.splitdrive(os.path.abspath(out_dir))[0]
    return drive[:1].upper() == src_letter


def read_keywords(args):
    kws = list(args.keyword or [])
    if args.keywords_file:
        with open(args.keywords_file, encoding="utf-8-sig") as f:
            kws += [line.strip() for line in f if line.strip()]
    return kws


def _pause():
    try:
        input("\nPress Enter to close...")
    except EOFError:
        pass


def _ask(prompt):
    while True:
        try:
            v = input(prompt).strip().strip('"')
        except EOFError:
            raise SystemExit(1)
        if v:
            return v


def _run_elevated(argv):
    """Start this program again with Administrator rights (Windows UAC prompt)."""
    import ctypes
    import subprocess
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, subprocess.list2cmdline(argv)
    else:
        exe = sys.executable
        params = subprocess.list2cmdline([os.path.abspath(__file__)] + argv)
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return rc > 32


def interactive():
    """Double-click mode: ask three questions and run a scan."""
    log("recover %s - find deleted text files" % __version__)
    log("-" * 44)
    log("Reads the disk only. Results must go to ANOTHER drive (e.g. a USB stick).")
    log("Works for txt, csv, json, log, code. Not for Word, Excel, photos.")
    log("")
    src = _ask("1) Drive to search (e.g. C) or a disk image file: ")
    word = _ask("2) A word or phrase that was inside the lost file: ")
    out = _ask("3) Folder for the results (e.g. E:\\recovered): ")
    argv = ["--pause", "scan", src, "-o", out, "-k", word, "-i"]
    path, letter = resolve_source(src)
    if os.name == "nt" and path.startswith("\\\\.\\") and not is_admin():
        if same_volume(letter, out):
            log("\nThe results folder is on the drive you are searching (%s:)." % letter)
            log("That can overwrite the data you want back. Use a USB stick.")
            _pause()
            return 1
        log("\nReading a whole drive needs Administrator rights.")
        log("Windows will ask for permission - press 'Yes'. A new window will open.")
        if not _run_elevated(argv):
            log("Permission was not given.")
            _pause()
            return 1
        return 0
    return main(argv)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
        if not argv:
            return interactive()
    if "--pause" in argv:
        argv = [a for a in argv if a != "--pause"]
        try:
            return main(argv)
        except SystemExit as e:
            if isinstance(e.code, int) or e.code is None:
                return e.code or 0
            log(str(e.code))
            return 1
        finally:
            _pause()

    ap = argparse.ArgumentParser(
        prog="recover",
        description="Find and rebuild deleted plain-text files from a raw disk or disk image. "
                    "Run without arguments for a simple question-and-answer mode.")
    ap.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = ap.add_subparsers(dest="cmd")

    sc = sub.add_parser("scan", help="scan a disk/image and rebuild texts")
    sc.add_argument("source", help="drive letter (C:) on Windows, a device (/dev/sdb1) or a disk image file")
    sc.add_argument("-o", "--out", required=True, help="output folder - must be on ANOTHER drive (e.g. a USB stick)")
    sc.add_argument("-k", "--keyword", action="append", help="text that was inside the lost file (repeatable)")
    sc.add_argument("--keywords-file", help="UTF-8 file with one keyword per line")
    sc.add_argument("-p", "--pattern", help="regular expression that appears all over the lost file")
    sc.add_argument("--min-count", type=int, default=1, help="pattern matches needed in one cluster (default 1)")
    sc.add_argument("-i", "--ignore-case", action="store_true", help="ignore upper/lower case (ASCII letters)")
    sc.add_argument("--cluster", type=int, default=4096, help="file-system cluster size in bytes (default 4096)")
    sc.add_argument("--max-run", type=int, default=64, help="max neighbour clusters taken around a seed (default 64)")
    sc.add_argument("--max-mb", type=int, default=512, help="stop after collecting this many MB of pieces (default 512)")
    sc.add_argument("--min-overlap", type=int, default=64, help="bytes two pieces must share to be glued (default 64)")
    sc.add_argument("--start", type=int, default=0, help="byte offset to start at (default 0)")
    sc.add_argument("--length", type=int, default=0, help="bytes to read (default: whole source)")
    sc.add_argument("--allow-same-drive", action="store_true",
                    help="allow writing output to the drive being scanned (NOT recommended)")

    bd = sub.add_parser("build", help="rebuild again from an earlier scan's fragments.bin")
    bd.add_argument("out", help="output folder of an earlier scan")
    bd.add_argument("-k", "--keyword", action="append", help="keywords to count in the report")
    bd.add_argument("--keywords-file")
    bd.add_argument("-i", "--ignore-case", action="store_true")
    bd.add_argument("--min-overlap", type=int, default=64)

    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 1

    keywords = read_keywords(args)

    if args.cmd == "scan":
        if not keywords and not args.pattern:
            ap.error("give at least one --keyword, --keywords-file or --pattern")
        path, letter = resolve_source(args.source)
        if same_volume(letter, args.out) and not args.allow_same_drive:
            raise SystemExit(
                "The output folder is on the drive you are scanning (%s:).\n"
                "Writing there can overwrite the very data you want back.\n"
                "Plug in a USB stick and use e.g. -o E:\\recovered" % letter)
        if path.startswith("\\\\.\\") and not is_admin():
            raise SystemExit("Reading a whole drive needs Administrator rights.\n"
                             "Open 'Command Prompt' with right click -> Run as administrator.")
        seeder = Seeder(keywords, args.pattern, args.min_count, args.ignore_case, args.cluster)
        frag_path = scan(args.source, args.out, seeder, cl=args.cluster, max_run=args.max_run,
                         max_frag_mb=args.max_mb, start=args.start, length=args.length)
        cl = args.cluster
    else:
        frag_path = os.path.join(args.out, "fragments.bin")
        if not os.path.exists(frag_path):
            raise SystemExit("No fragments.bin in %s" % args.out)
        with open(frag_path, "rb") as f:
            head = f.read(len(FRAG_MAGIC) + 4)
        cl = struct.unpack("<I", head[-4:])[0] if len(head) == len(FRAG_MAGIC) + 4 else 4096

    log("Rebuilding texts from pieces ...")
    frags = load_fragments(frag_path)
    results = build(frags, min_overlap=args.min_overlap, cl=cl)
    rows = write_results(results, args.out, keywords, args.ignore_case)
    summarize(rows, args.out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("\nStopped by user. Pieces found so far are in fragments.bin - "
            "run 'recover build <out>' to rebuild them.")
        sys.exit(130)
