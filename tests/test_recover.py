"""Tests on synthetic disk images (no real disk is touched).

Run:  python -m unittest discover -s tests -v
"""
import os
import random
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import recover as tr  # noqa: E402

CL = 4096


def make_text(lines, seed=1):
    rnd = random.Random(seed)
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf",
             "hotel", "india", "juliet", "kilo", "lima", "салом", "안녕하세요", "dunyo"]
    out = []
    for i in range(lines):
        out.append("%06d, %s" % (i, " ".join(rnd.choice(words) for _ in range(rnd.randint(3, 9)))))
    return ("\n".join(out) + "\n").encode("utf-8")


def to_clusters(data):
    cls = [data[i:i + CL] for i in range(0, len(data), CL)]
    cls[-1] = cls[-1] + b"\0" * (CL - len(cls[-1]))
    return cls


class Disk:
    """A fake disk: random binary clusters, with files written in fragments."""

    def __init__(self, n_clusters, seed=7):
        self.rnd = random.Random(seed)
        self.cl = [bytes(self.rnd.getrandbits(8) for _ in range(64)) * (CL // 64)
                   for _ in range(n_clusters)]
        self.free = list(range(n_clusters))
        self.rnd.shuffle(self.free)

    def write_fragmented(self, data, extent=(2, 4)):
        cls = to_clusters(data)
        i = 0
        while i < len(cls):
            n = self.rnd.randint(*extent)
            piece = cls[i:i + n]
            start = self._find_run(len(piece))
            for j, c in enumerate(piece):
                self.cl[start + j] = c
            i += n

    def _find_run(self, n):
        used = getattr(self, "_used", set())
        self._used = used
        while True:
            s = self.rnd.randrange(1, len(self.cl) - n - 1)
            span = range(s - 1, s + n + 1)  # keep a binary cluster on both sides
            if not any(k in used for k in span):
                used.update(span)
                return s

    def save(self, path):
        with open(path, "wb") as f:
            for c in self.cl:
                f.write(c)


class TextRecoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="txr_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_tool(self, img, *extra):
        out = os.path.join(self.tmp, "out")
        rc = tr.main(["scan", img, "-o", out] + list(extra))
        self.assertEqual(rc, 0)
        texts = []
        rec = os.path.join(out, "recovered")
        for name in sorted(os.listdir(rec)):
            with open(os.path.join(rec, name), "rb") as f:
                texts.append(f.read())
        return texts

    def test_cluster_classifier(self):
        self.assertEqual(tr.cluster_text(b"a" * CL, 16), (b"a" * CL, True))
        tail = b"hello world, end of file" + b"\0" * (CL - 24)
        self.assertEqual(tr.cluster_text(tail, 16), (b"hello world, end of file", False))
        self.assertIsNone(tr.cluster_text(b"ab\0cd" + b"x" * (CL - 5), 16)[0])
        self.assertIsNone(tr.cluster_text(bytes(range(256)) * 16, 16)[0])

    def test_contiguous_file_recovered_exactly(self):
        text = make_text(400)
        disk = Disk(600)
        disk.write_fragmented(text, extent=(1000, 1000))  # one piece
        img = os.path.join(self.tmp, "d.img")
        disk.save(img)
        texts = self.run_tool(img, "-p", r"\n\d{6}, ", "--min-count", "5")
        self.assertEqual(texts[0], text)

    def test_fragmented_versions_are_glued(self):
        """Three saved versions of a growing file, each scattered in 2-4 cluster pieces.
        No single copy survives whole, but together they cover the file."""
        full = make_text(3000)
        v1 = full[:len(full) // 3]
        v2 = full[:2 * len(full) // 3]
        disk = Disk(2500)
        for v in (v1, v2, full):
            disk.write_fragmented(v)
        img = os.path.join(self.tmp, "d.img")
        disk.save(img)
        texts = self.run_tool(img, "-p", r"\n\d{6}, ", "--min-count", "5")

        self.assertTrue(texts)
        for t in texts:  # nothing invented: every result is a real slice of the file
            self.assertIn(t, full)
        best = texts[0]
        # Gluing must beat the longest single piece (4 clusters) by far.
        self.assertGreater(len(best), 12 * CL)
        covered = sum(len(t) for t in texts)
        self.assertGreater(covered, 0.6 * len(full))

    def test_keyword_seeds_take_neighbours(self):
        text = make_text(200)
        needle = b"UNIQUE-MARKER-42"
        mid = len(text) // 2
        text = text[:mid] + needle + text[mid:]
        disk = Disk(400)
        disk.write_fragmented(text, extent=(1000, 1000))
        img = os.path.join(self.tmp, "d.img")
        disk.save(img)
        texts = self.run_tool(img, "-k", "unique-marker-42", "-i")
        self.assertEqual(texts[0], text)

    def test_output_on_scanned_drive_is_refused(self):
        if os.name != "nt":
            self.skipTest("drive letters are Windows only")
        with self.assertRaises(SystemExit):
            tr.main(["scan", "C:", "-o", "C:\\txr_out", "-k", "x"])

    def test_build_again_from_fragments(self):
        text = make_text(300)
        disk = Disk(400)
        disk.write_fragmented(text, extent=(1000, 1000))
        img = os.path.join(self.tmp, "d.img")
        disk.save(img)
        self.run_tool(img, "-p", r"\n\d{6}, ", "--min-count", "5")
        out = os.path.join(self.tmp, "out")
        self.assertEqual(tr.main(["build", out]), 0)
        with open(os.path.join(out, "recovered", "0001.txt"), "rb") as f:
            self.assertEqual(f.read(), text)

    def test_chunk_boundaries(self):
        """Pieces that cross the internal read-buffer boundary must not be cut."""
        text = make_text(900)
        disk = Disk(700)
        disk.write_fragmented(text, extent=(1000, 1000))
        img = os.path.join(self.tmp, "d.img")
        disk.save(img)
        out = os.path.join(self.tmp, "out")
        seeder = tr.Seeder([], r"\n\d{6}, ", 5, False, CL)
        frag = tr.scan(img, out, seeder, cl=CL, chunk_mb=1, max_run=8)
        res = tr.build(tr.load_fragments(frag))
        self.assertEqual(res[0][0], text)


if __name__ == "__main__":
    unittest.main()
