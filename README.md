# recover

Find and rebuild **deleted plain-text files** straight from the disk — even when
they are fragmented and ordinary undelete tools say the file is damaged.

<p align="center">
  <a href="https://github.com/rakhimov8/recover/releases/latest/download/recover.exe">
    <img src="https://img.shields.io/badge/Download-recover.exe%20for%20Windows-2ea44f?style=for-the-badge&logo=windows&logoColor=white" alt="Download recover.exe for Windows">
  </a>
  <br>
  <sub>No installation · no Python needed · <a href="https://github.com/rakhimov8/recover/releases">all versions</a></sub>
</p>

```
recover scan C: -o E:\recovered -k "a word that was in the file"
```

## Why another recovery tool?

Tools like Recuva or PhotoRec look for a file's *start* and *end* and copy what is in
between. That fails when the file system stored the file in small pieces scattered
over the disk (very common on busy SSDs): you get the first few kilobytes and then
garbage.

recover works the other way round. It does not need the file's metadata at all:

1. **Scan** – reads the raw disk, read-only, cluster by cluster (4 KB). A cluster is a
   *seed* when it contains your keyword, or enough matches of your pattern. Around every
   seed it also takes the neighbouring clusters that still look like text.
2. **Build** – programs that save often (autosave, progress files, logs) leave many
   older copies on disk. Their pieces overlap, so recover glues them together by
   their shared text, drops duplicates, and writes the longest reconstructions it can.

It was written after a real case: a 12,000-line progress file was deleted on a laptop.
Undelete tools could only return its first few kilobytes; the pieces collected and glued
by this approach brought back thousands of lines.

## What it can and cannot do

| Works for | Does **not** work for |
|---|---|
| `.txt` `.csv` `.json` `.log` `.md` `.xml` `.html`, source code, config files | `.docx` `.xlsx` `.pptx` `.zip` `.jpg` `.png` `.pdf` (compressed — loose pieces are unreadable) |
| UTF-8, ASCII and legacy 8-bit encodings (EUC-KR/CP949, CP1251, …) | UTF-16 files (most are UTF-8 today) |
| Files deleted recently, or with many saved versions | Space that was overwritten, or zeroed by SSD **TRIM** |

Every result is real data from your disk — nothing is invented — but the result can be
**incomplete**, and two different text files that happened to lie side by side can end up
in one result. Always read what you get.

## Before you start (important)

1. **Stop using the computer** as much as possible. Every new file can overwrite the data.
2. **Save results to another drive** — a USB stick. The tool refuses to write to the
   drive it scans.
3. Do not install anything on the affected drive. Run the tool from the USB stick.

## Download

**Windows:** get `recover.exe` from the
[Releases page](https://github.com/rakhimov8/recover/releases/latest). No installation,
no Python needed. Windows may show "Windows protected your PC" the first time because the
file is not code-signed — click *More info* → *Run anyway*.

**Any system with Python 3.8+:** download `recover.py` — it uses only the standard library.

Reading a whole drive needs Administrator rights (Windows) or root (Linux/macOS).
A disk *image* file needs no special rights.

## Usage

### Easy way (Windows)

Copy `recover.exe` to a USB stick and double-click it. Answer three questions — the drive,
a word that was in the file, and a results folder on the USB stick. Windows will ask for
Administrator permission; press *Yes*.

### Command line

```
recover scan SOURCE -o OUTPUT_FOLDER [what to look for]
```

(`recover.exe ...` on Windows, or `python recover.py ...` with Python.)

`SOURCE` is a drive letter (`C:`), a device (`/dev/sdb1`) or a disk image file.

What to look for — use at least one:

| Option | Meaning |
|---|---|
| `-k WORD` | text that was inside the file. Repeat for more words. |
| `--keywords-file list.txt` | many keywords, one per line |
| `-p REGEX --min-count N` | a pattern that appears all over the file, e.g. a date format in a log |
| `-i` | ignore upper/lower case |

Examples:

```
# notes that mentioned "invoice" or "Kim"
recover scan C: -o E:\out -k invoice -k Kim

# a CSV whose every line starts with a date like 2026-12-07
recover scan C: -o E:\out -p "\n2026-\d\d-\d\d," --min-count 10

# a JSON list of strings: many '", "' separators in every 4 KB piece
recover scan C: -o E:\out -p "\", \"" --min-count 40

# work on an image made with dd / FTK Imager instead of the live disk
recover scan laptop.img -o out -k invoice
```

**Tip:** keywords only find the parts of the file *near* the keyword. If you can describe
something that appears in **every part** of the file (a separator, a date format, a
repeated word), use `--pattern` — it finds much more.

### Output

```
OUTPUT_FOLDER/
  recovered/0001.txt   longest reconstruction first
  recovered/0002.txt
  report.csv           size, lines, keyword hits, pieces used, disk offset
  fragments.bin        raw pieces found by the scan
```

Re-run only the gluing step (fast, no disk reading) with different settings:

```
recover build E:\out --min-overlap 32 -k invoice
```

### All options

```
recover scan --help
```

| Option | Default | |
|---|---|---|
| `--cluster` | 4096 | file-system cluster size |
| `--max-run` | 64 | neighbour clusters taken around a seed |
| `--min-overlap` | 64 | bytes two pieces must share to be glued (lower = more gluing, more risk) |
| `--max-mb` | 512 | stop when this much has been collected |
| `--start` / `--length` | whole disk | scan only part of the source (bytes) |

Speed is limited by the disk, not by the tool: roughly 10–20 minutes per 100 GB on an SSD.
Press **Ctrl+C** any time — what was found so far is kept, rebuild it with `build`.

## Tests

```
python -m unittest discover -s tests -v
```

The tests build fake disk images with files scattered in 2–4 cluster pieces and check that
the pieces are glued back without inventing anything. No real disk is touched.

## Build the exe yourself

```
pip install pyinstaller
pyinstaller --onefile --console --name recover recover.py
```

The exe appears in `dist\recover.exe`.

## Safety

* The source is opened **read-only**. Nothing is ever written to it.
* No network access, no telemetry.
* Recovered files may contain other people's private data. Handle them carefully and
  delete them when you are done.

## License

MIT — see [LICENSE](LICENSE).

---

## O'zbekcha qisqacha

O'chib ketgan **oddiy matnli** fayllarni (txt, csv, json, log, kod) to'g'ridan-to'g'ri
diskdan topib, bo'laklarini qayta yig'adi. Fayl diskda mayda bo'laklarga bo'linib ketgan
bo'lsa ham ishlaydi. Word, Excel, rasm fayllarini tiklay olmaydi.

1. Kompyuterdan iloji boricha foydalanmang — yangi fayllar eski ma'lumotni ustidan yozadi.
2. [Releases](https://github.com/rakhimov8/recover/releases/latest) dan `recover.exe` ni
   fleshkaga yuklab, ikki marta bosing. Windows ruxsat so'raganda *Ha* ni bosing.
3. Diskni (`C`), fayl ichida bo'lgan biror so'zni va natija papkasini (fleshkada) kiriting.
4. Natija `recovered\0001.txt` da — eng uzuni birinchi.

## 한국어 요약

삭제된 **텍스트 파일**(txt, csv, json, log, 소스 코드)을 디스크에서 직접 찾아 조각을 다시
이어 붙입니다. 파일이 여러 조각으로 흩어져 있어도 동작합니다. Word, Excel, 사진은 복구할 수 없습니다.

1. 컴퓨터 사용을 최대한 멈추세요. 새 파일이 지워진 데이터를 덮어씁니다.
2. [Releases](https://github.com/rakhimov8/recover/releases/latest)에서 `recover.exe`를 USB에
   내려받아 더블클릭하세요. 관리자 권한을 물으면 *예*를 누르세요.
3. 드라이브(`C`), 파일 안에 있던 단어, 결과 폴더(USB)를 입력하세요.
4. 결과는 `recovered\0001.txt` — 가장 긴 것이 첫 번째입니다.
