"""فایل‌های چندچپتری: آرشیوی (مثل 11-20.zip) که داخلش هر چپتر یکی از این‌هاست:
  • یه ZIP/RAR/PDF جدا
  • یه پوشه‌ی پر از عکس (مثل «Flow Ch00/Flow-c00---001.jpg ...») ← kind = "folder"
"""
import gc
import io
import os
import re
from collections import defaultdict

import img2pdf
import pypdf

from services.chapter_detect import detect_chapter_number, has_chapter_keyword, to_ascii_digits
from services.converters import (
    IMAGE_EXTENSIONS,
    _archive_to_pdf_with_stats,
    _classify_entry,
    _natural_sort_key,
    _new_stats,
    _to_img2pdf_bytes,
)

CHAPTER_KINDS = ("zip", "rar", "pdf")
FOLDER = "folder"
_JUNK_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
_RANGE_RE = re.compile(r"(\d+)\s*[-_–—~]\s*(\d+)")
MAX_RANGE = 500


def parse_range(filename):
    """
    بازه‌ی چپترها از اسم فایل بیرونی: «11-20» ← (11, 20)، «1_10» ← (1, 10).
    اگه الگو نبود یا بازه نامعتبر بود None.
    """
    stem = os.path.splitext(to_ascii_digits(filename or ""))[0]
    m = _RANGE_RE.search(stem)
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    if a < 0 or b < a or b - a > MAX_RANGE:
        return None
    return a, b


def _is_junk(name):
    parts = name.replace("\\", "/").split("/")
    base = parts[-1]
    return (
        not base
        or name.endswith("/")
        or "__MACOSX" in parts
        or base.startswith(".")
        or base.lower() in _JUNK_NAMES
    )


def _norm(name):
    return name.replace("\\", "/").strip("/")


def _base(path):
    return path.rsplit("/", 1)[-1]


def _folder_number(path):
    """شماره‌ی چپتر از اسم پوشه؛ اسم‌های بازه‌ای مثل Flow_Ch00_10 شماره حساب نمیشن. چپتر ۰ هم معتبره."""
    base = _base(path)
    if not base or parse_range(base) is not None:
        return None
    return detect_chapter_number(base, allow_zero=True)


def _image_members(archive):
    """(اسم اصلی داخل آرشیو، مسیر نرمال‌شده) همه‌ی عکس‌های داخل آرشیو (بر اساس پسوند)."""
    out = []
    for name in archive.namelist():
        if _is_junk(name):
            continue
        if name.lower().endswith(IMAGE_EXTENSIONS):
            out.append((name, _norm(name)))
    return out


def _find_chapter_dirs(image_paths):
    """
    از مسیر عکس‌ها تشخیص میده کدوم پوشه‌ها «چپتر» هستن. خروجی: لیست مسیر پوشه‌ها ("" یعنی ریشه).
    قانون‌ها:
      • پوشه‌ای که خودش مستقیم عکس داره ← یه چپتره (زیرپوشه‌هاش هم داخلش میان)
      • پوشه‌ی بازه‌ای (Flow_Ch00_10)، ریشه، یا پوشه‌ای که ≥۲ زیرپوشه‌ی شماره‌دار داره ← فقط ظرفه، میریم داخلش
      • پوشه‌ی بدون عکس مستقیم ولی با اسم شماره‌دار (Chapter 5) ← یه چپتر (کل زیرپوشه‌ها)
    """
    direct = defaultdict(list)
    children = defaultdict(set)
    for p in image_paths:
        parts = p.split("/")
        d = parts[:-1]
        direct["/".join(d)].append(p)
        for i in range(len(d)):
            children["/".join(d[:i])].add("/".join(d[:i + 1]))

    result = []

    def kids(d):
        return sorted(children.get(d, ()), key=_natural_sort_key)

    def visit(d):
        ks = kids(d)
        # فقط زیرپوشه‌هایی با کلمه‌ی کلیدی (Ch01، فصل ۳ ...) نشونه‌ی «ظرفِ چند چپتر» حساب میشن؛
        # «part1»/«part2» داخل یه چپتر نباید جدا بشن
        numbered = {_folder_number(k) for k in ks if has_chapter_keyword(_base(k))} - {None}
        if d == "" or parse_range(_base(d)) is not None:
            container = True
        elif direct.get(d):
            result.append(d)
            return
        elif len(numbered) >= 2:
            container = True
        elif _folder_number(d) is not None:
            result.append(d)
            return
        else:
            container = True  # پوشه‌ی ظرف عمومی (مثلاً اسم مانهوا)

        before = len(result)
        for k in ks:
            visit(k)
        if len(result) == before and direct.get(d):
            result.append(d)  # ریشه/بازه‌ای که فقط خودش عکس داره

    visit("")
    return result


def folder_images(archive, folder):
    """اسم‌های اصلیِ عکس‌های یه پوشه‌ی چپتر (با زیرپوشه‌ها)، به ترتیب طبیعیِ اسم."""
    prefix = f"{folder}/" if folder else ""
    members = [
        (orig, norm) for orig, norm in _image_members(archive)
        if norm.startswith(prefix) and (folder or "/" not in norm)
    ]
    members.sort(key=lambda m: _natural_sort_key(m[1]))
    return [orig for orig, _ in members]


def list_inner_chapters(archive):
    """
    چپترهای داخل آرشیو رو برمی‌گردونه: لیست (اسم داخل آرشیو، نوع، شماره‌ی چپتر یا None)
    مرتب‌شده بر اساس شماره‌ی چپتر (بدون‌شماره‌ها آخر، به ترتیب طبیعی اسم).
    نوع: "zip" / "rar" / "pdf" (فایل جدا) یا "folder" (پوشه‌ی عکس؛ اسم = مسیر پوشه).
    archive: خروجی services.converters._open_archive
    """
    entries = []
    for name in archive.namelist():
        if _is_junk(name):
            continue
        if name.lower().endswith(IMAGE_EXTENSIONS):
            continue  # عکس‌ها پایین‌تر به‌صورت پوشه‌ی چپتر بررسی میشن
        kind = _classify_entry(name, b"")
        if kind is None:
            # پسوند ناشناخته؛ از روی محتوا حدس بزن (مثلاً آرشیوی که پسوندش پاک شده)
            kind = _classify_entry(name, archive.read(name))
        if kind not in CHAPTER_KINDS:
            continue
        label = os.path.splitext(os.path.basename(name))[0]
        entries.append((name, kind, detect_chapter_number(label)))

    # پوشه‌های پر از عکس
    for folder in _find_chapter_dirs([norm for _o, norm in _image_members(archive)]):
        entries.append((folder, FOLDER, _folder_number(folder)))

    entries.sort(key=lambda e: (
        e[2] is None,
        e[2] if e[2] is not None else 0,
        _natural_sort_key(e[0]),
    ))
    return entries


def folder_to_pdf(archive, folder):
    """عکس‌های یه پوشه‌ی چپتر رو به ترتیب اسم توی یه PDF می‌چسبونه؛ (pdf_bytes یا None, stats)."""
    stats = _new_stats()
    writer = pypdf.PdfWriter()
    added = 0
    for n, name in enumerate(folder_images(archive, folder), 1):
        try:
            ready = _to_img2pdf_bytes(archive.read(name))
            if ready is None:
                stats["bad_images"] += 1
                continue
            reader = pypdf.PdfReader(io.BytesIO(img2pdf.convert([ready])))
            for page in reader.pages:
                writer.add_page(page)
            added += 1
        except Exception:
            stats["bad_images"] += 1
        finally:
            ready = None
            if n % 10 == 0:
                gc.collect()
    if not added:
        return None, stats
    stats["images"] = added
    stats["pages"] = len(writer.pages)
    out = io.BytesIO()
    try:
        writer.write(out)
    except Exception:
        return None, stats
    gc.collect()
    return out.getvalue(), stats


def chapter_pdf(archive, name, kind):
    """PDFِ آماده‌ی یه چپتر (هر نوعی)؛ (pdf_bytes یا None, stats). برای کارهای سنگین توی ترد صدا بزن."""
    if kind == FOLDER:
        return folder_to_pdf(archive, name)
    data = archive.read(name)
    if kind == "pdf":
        return data, _new_stats()
    return _archive_to_pdf_with_stats(data, kind)
