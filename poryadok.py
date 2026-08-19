#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Порядок — утилита для наведения порядка в файловом хранилище.

Что делает:
  * раскладывает файлы по папкам-категориям (Документы, Изображения, Видео, ...);
  * находит мусор (временные файлы, недокачки, нулевые файлы, служебный хлам ОС);
  * находит старьё — файлы, которые не менялись дольше N дней;
  * по умолчанию НИЧЕГО не трогает: показывает план и делает HTML-отчёт;
  * ничего не удаляет — мусор в худшем случае переезжает в папку "_Мусор";
  * пишет журнал операций, любой запуск можно откатить одной командой.

Требуется только Python 3.8+ (никаких внешних библиотек).
Автор помощи: Claude. Лицензия: делайте что хотите.
"""

import argparse
import html
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

VERSION = "1.0"

# --------------------------------------------------------------------------
# Настройки: категории и правила
# --------------------------------------------------------------------------

CATEGORIES = {
    "Документы": [
        ".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".tex",
        ".pages", ".epub", ".fb2", ".mobi", ".djvu", ".xps",
    ],
    "Таблицы": [".xls", ".xlsx", ".xlsm", ".ods", ".csv", ".tsv", ".numbers"],
    "Презентации": [".ppt", ".pptx", ".odp", ".key"],
    "Изображения": [
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif", ".webp",
        ".heic", ".heif", ".svg", ".ico", ".raw", ".cr2", ".nef", ".arw", ".dng",
    ],
    "Видео": [
        ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v",
        ".mpg", ".mpeg", ".3gp", ".ts",
    ],
    "Аудио": [
        ".mp3", ".wav", ".flac", ".aac", ".ogg", ".oga", ".m4a", ".wma",
        ".opus", ".aiff", ".mid", ".midi",
    ],
    "Архивы": [
        ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz",
        ".iso", ".cab", ".zst",
    ],
    "Установщики": [
        ".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".apk", ".appimage",
        ".msix", ".flatpakref",
    ],
    "Код": [
        ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".h", ".cpp",
        ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".kt", ".sh",
        ".bat", ".ps1", ".sql", ".html", ".htm", ".css", ".json", ".xml",
        ".yml", ".yaml", ".toml", ".ini",
    ],
    "Шрифты": [".ttf", ".otf", ".woff", ".woff2", ".fon"],
    "Торренты": [".torrent"],
    "Электронная почта": [".eml", ".msg", ".pst", ".ost", ".mbox"],
}

OTHER_DIR = "Прочее"
JUNK_DIR = "_Мусор"
ARCHIVE_DIR = "_Архив"
META_DIR = "_poryadok"          # сюда кладутся журналы и отчёты

# Мусор по имени файла (точное совпадение, регистр не важен)
JUNK_NAMES = {
    ".ds_store", "thumbs.db", "ehthumbs.db", "desktop.ini", "icon\r",
    ".spotlight-v100", ".trashes", "._.ds_store",
}
# Мусор по расширению
JUNK_EXTS = {
    ".tmp", ".temp", ".crdownload", ".part", ".partial", ".download",
    ".!ut", ".dmp", ".~lock",
}
# Мусор по маске имени
JUNK_PATTERNS = [
    re.compile(r"^~\$"),            # временные файлы Office
    re.compile(r"^\._"),            # ресурсные форки macOS
    re.compile(r"\.tmp\.\w+$", re.I),
]

EXT_TO_CATEGORY = {}
for _cat, _exts in CATEGORIES.items():
    for _e in _exts:
        EXT_TO_CATEGORY[_e] = _cat

MANAGED_DIRS = set(CATEGORIES) | {OTHER_DIR, JUNK_DIR, ARCHIVE_DIR, META_DIR}


# --------------------------------------------------------------------------
# Вспомогательное
# --------------------------------------------------------------------------

def human_size(n):
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024 or unit == "ТБ":
            return ("%.0f %s" % (n, unit)) if unit == "Б" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "%.1f ТБ" % n


def human_age(days):
    if days < 1:
        return "сегодня"
    if days < 30:
        return "%d дн." % days
    if days < 365:
        return "%d мес." % (days // 30)
    years = days / 365.0
    return "%.1f г." % years


def now_stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def unique_path(dest: Path):
    """Возвращает путь, который точно не занят: file.txt -> file (2).txt"""
    if not dest.exists():
        return dest
    stem, suffix, parent = dest.stem, dest.suffix, dest.parent
    i = 2
    while True:
        cand = parent / ("%s (%d)%s" % (stem, i, suffix))
        if not cand.exists():
            return cand
        i += 1


def is_junk(path: Path, size: int):
    name = path.name
    low = name.lower()
    if low in JUNK_NAMES:
        return "служебный файл системы"
    if path.suffix.lower() in JUNK_EXTS:
        return "временный файл / недокачка"
    for pat in JUNK_PATTERNS:
        if pat.search(name):
            return "временный файл"
    if size == 0:
        return "пустой файл (0 байт)"
    return None


def categorize(path: Path):
    return EXT_TO_CATEGORY.get(path.suffix.lower(), OTHER_DIR)


# --------------------------------------------------------------------------
# Сканирование
# --------------------------------------------------------------------------

def iter_files(root: Path, recursive: bool, include_hidden: bool):
    """Отдаёт файлы, пропуская служебные папки самой утилиты."""
    if not recursive:
        try:
            entries = sorted(root.iterdir())
        except PermissionError:
            return
        for p in entries:
            if p.is_symlink() or not p.is_file():
                continue
            if not include_hidden and p.name.startswith(".") and p.name.lower() not in JUNK_NAMES:
                continue
            yield p
        return

    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        rel_first = cur.relative_to(root).parts[0] if cur != root else None
        if rel_first in MANAGED_DIRS:
            dirnames[:] = []
            continue
        dirnames[:] = [
            d for d in dirnames
            if d not in MANAGED_DIRS and (include_hidden or not d.startswith("."))
        ]
        for fn in sorted(filenames):
            p = cur / fn
            if p.is_symlink() or not p.is_file():
                continue
            if not include_hidden and fn.startswith(".") and fn.lower() not in JUNK_NAMES:
                continue
            yield p


def scan(args):
    root = args.folder
    now = time.time()
    old_seconds = args.old_days * 86400
    items = []

    for p in iter_files(root, args.recursive, args.include_hidden):
        try:
            st = p.stat()
        except OSError:
            continue
        size = st.st_size
        mtime = st.st_mtime
        age_days = int((now - mtime) // 86400)
        junk_reason = is_junk(p, size)
        item = {
            "path": p,
            "rel": str(p.relative_to(root)),
            "size": size,
            "mtime": mtime,
            "age_days": age_days,
            "category": categorize(p),
            "junk": junk_reason,
            "old": (not junk_reason) and (now - mtime) > old_seconds,
        }
        items.append(item)
    return items


def find_empty_dirs(root: Path, recursive: bool):
    if not recursive:
        return []
    empties = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        cur = Path(dirpath)
        if cur == root:
            continue
        if cur.relative_to(root).parts[0] in MANAGED_DIRS:
            continue
        try:
            if not any(cur.iterdir()):
                empties.append(cur)
        except OSError:
            pass
    return empties


# --------------------------------------------------------------------------
# План действий
# --------------------------------------------------------------------------

def build_plan(items, args):
    """Возвращает список операций: (item, назначение, причина)."""
    root = args.folder
    plan = []
    for it in items:
        src = it["path"]
        if it["junk"]:
            if not args.no_junk:
                dst_dir = root / JUNK_DIR
                plan.append((it, dst_dir / src.name, "мусор: " + it["junk"]))
            continue
        if it["old"] and args.archive_old:
            year = datetime.fromtimestamp(it["mtime"]).strftime("%Y")
            dst_dir = root / ARCHIVE_DIR / year / it["category"]
            plan.append((it, dst_dir / src.name, "не менялся %s" % human_age(it["age_days"])))
            continue
        dst_dir = root / it["category"]
        if args.by_date:
            dst_dir = dst_dir / datetime.fromtimestamp(it["mtime"]).strftime("%Y")
        dst = dst_dir / src.name
        if dst.resolve() == src.resolve():
            continue
        if src.parent == dst_dir:
            continue
        plan.append((it, dst, "категория: " + it["category"]))
    return plan


# --------------------------------------------------------------------------
# Отчёты
# --------------------------------------------------------------------------

def console_report(items, plan, empty_dirs, args):
    root = args.folder
    total_size = sum(i["size"] for i in items)
    junk = [i for i in items if i["junk"]]
    old = [i for i in items if i["old"]]

    by_cat = {}
    for i in items:
        if i["junk"]:
            continue
        c = by_cat.setdefault(i["category"], {"n": 0, "size": 0})
        c["n"] += 1
        c["size"] += i["size"]

    print()
    print("=" * 68)
    print("  ПОРЯДОК v%s  —  %s" % (VERSION, root))
    print("=" * 68)
    print("  Файлов найдено: %d   Общий объём: %s" % (len(items), human_size(total_size)))
    print("  Режим: %s" % ("ПРИМЕНЕНИЕ ИЗМЕНЕНИЙ" if args.apply else "предпросмотр (ничего не меняется)"))
    print()

    print("  Что где лежит")
    print("  " + "-" * 64)
    for cat, d in sorted(by_cat.items(), key=lambda kv: -kv[1]["size"]):
        print("   %-22s %6d файл(ов)   %10s" % (cat, d["n"], human_size(d["size"])))
    print()

    if junk:
        jsize = sum(i["size"] for i in junk)
        print("  Мусор: %d файл(ов), %s" % (len(junk), human_size(jsize)))
        for i in junk[:10]:
            print("     %-45s  %s" % (i["rel"][:45], i["junk"]))
        if len(junk) > 10:
            print("     ... и ещё %d" % (len(junk) - 10))
        print()

    if old:
        osize = sum(i["size"] for i in old)
        print("  Старьё (не менялось дольше %d дн.): %d файл(ов), %s"
              % (args.old_days, len(old), human_size(osize)))
        for i in sorted(old, key=lambda x: -x["size"])[:10]:
            print("     %-40s %8s  %s" % (i["rel"][:40], human_size(i["size"]), human_age(i["age_days"])))
        if len(old) > 10:
            print("     ... и ещё %d" % (len(old) - 10))
        if not args.archive_old:
            print("     (перенести их в %s можно флагом --archive-old)" % ARCHIVE_DIR)
        print()

    big = sorted(items, key=lambda x: -x["size"])[:5]
    if big:
        print("  Самые крупные файлы")
        for i in big:
            print("     %-45s %10s" % (i["rel"][:45], human_size(i["size"])))
        print()

    if empty_dirs:
        print("  Пустых папок: %d%s" % (
            len(empty_dirs),
            "" if args.remove_empty_dirs else "  (удалить: --remove-empty-dirs)"))
        print()

    print("  План: переместить %d файл(ов)" % len(plan))
    print("  " + "-" * 64)
    limit = len(plan) if args.verbose else 25
    for it, dst, reason in plan[:limit]:
        print("   %-38s -> %s" % (it["rel"][:38], str(dst.relative_to(root))))
    if len(plan) > limit:
        print("   ... и ещё %d (показать все: --verbose)" % (len(plan) - limit))
    print()


def write_html_report(items, plan, empty_dirs, args, journal_name=None):
    root = args.folder
    out_dir = root / META_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / ("отчёт-%s.html" % now_stamp())

    total_size = sum(i["size"] for i in items)
    junk = [i for i in items if i["junk"]]
    old = [i for i in items if i["old"]]
    by_cat = {}
    for i in items:
        if i["junk"]:
            continue
        c = by_cat.setdefault(i["category"], {"n": 0, "size": 0})
        c["n"] += 1
        c["size"] += i["size"]

    e = html.escape
    max_size = max([d["size"] for d in by_cat.values()] or [1])

    rows_cat = "".join(
        '<tr><td>{c}</td><td class="n">{n}</td><td class="n">{s}</td>'
        '<td class="barcell"><span class="bar" style="width:{w:.1f}%"></span></td></tr>'.format(
            c=e(cat), n=d["n"], s=e(human_size(d["size"])), w=100.0 * d["size"] / max_size)
        for cat, d in sorted(by_cat.items(), key=lambda kv: -kv[1]["size"])
    )
    rows_junk = "".join(
        "<tr><td>{p}</td><td>{r}</td><td class='n'>{s}</td></tr>".format(
            p=e(i["rel"]), r=e(i["junk"]), s=e(human_size(i["size"])))
        for i in sorted(junk, key=lambda x: -x["size"])[:300]
    ) or "<tr><td colspan='3' class='muted'>мусора не найдено</td></tr>"
    rows_old = "".join(
        "<tr><td>{p}</td><td class='n'>{s}</td><td class='n'>{a}</td></tr>".format(
            p=e(i["rel"]), s=e(human_size(i["size"])), a=e(human_age(i["age_days"])))
        for i in sorted(old, key=lambda x: -x["size"])[:300]
    ) or "<tr><td colspan='3' class='muted'>старых файлов нет</td></tr>"
    rows_plan = "".join(
        "<tr><td>{s}</td><td class='arrow'>&rarr;</td><td>{d}</td><td class='muted'>{r}</td></tr>".format(
            s=e(it["rel"]), d=e(str(dst.relative_to(root))), r=e(reason))
        for it, dst, reason in plan[:1000]
    ) or "<tr><td colspan='4' class='muted'>перемещать нечего — уже порядок</td></tr>"

    mode = "изменения применены" if args.apply else "предпросмотр — файлы не тронуты"
    undo_line = ""
    if journal_name:
        undo_line = ("<p class='undo'>Откатить: <code>python poryadok.py --undo %s</code></p>"
                     % e(journal_name))

    doc = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Порядок — отчёт</title>
<style>
  :root {{ color-scheme: light dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; padding:32px; font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Ubuntu,sans-serif;
         background:#f6f6f4; color:#1c1b19; }}
  .wrap {{ max-width: 980px; margin: 0 auto; }}
  h1 {{ font-size:24px; margin:0 0 4px; letter-spacing:-.01em; }}
  h2 {{ font-size:16px; margin:34px 0 10px; letter-spacing:-.01em; }}
  .sub {{ color:#6b6a66; font-size:13px; margin:0 0 24px; word-break:break-all; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin:20px 0 8px; }}
  .card {{ background:#fff; border:1px solid #e4e3df; border-radius:10px; padding:14px 16px; }}
  .card .v {{ font-size:22px; font-weight:600; letter-spacing:-.02em; }}
  .card .k {{ font-size:12px; color:#6b6a66; margin-top:2px; }}
  table {{ width:100%; border-collapse:collapse; background:#fff; border:1px solid #e4e3df;
           border-radius:10px; overflow:hidden; font-size:13.5px; }}
  th {{ text-align:left; font-weight:600; font-size:12px; color:#6b6a66; padding:9px 12px;
        border-bottom:1px solid #e4e3df; background:#fafaf8; }}
  td {{ padding:8px 12px; border-bottom:1px solid #f0efec; word-break:break-all; }}
  tr:last-child td {{ border-bottom:none; }}
  th.n, td.n {{ text-align:right; white-space:nowrap; font-variant-numeric:tabular-nums; }}
  .muted {{ color:#8a8983; }}
  .arrow {{ color:#8a8983; width:24px; text-align:center; }}
  .barcell {{ width:32%; }}
  .bar {{ display:block; height:8px; border-radius:4px; background:#c96442; }}
  .mode {{ display:inline-block; padding:3px 10px; border-radius:99px; font-size:12px;
           background:#eceae4; color:#5a5852; }}
  .undo code {{ background:#eceae4; padding:2px 6px; border-radius:5px; }}
  footer {{ margin-top:36px; color:#8a8983; font-size:12px; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background:#191917; color:#eceae4; }}
    .card, table {{ background:#232320; border-color:#34342f; }}
    th {{ background:#1f1f1d; border-color:#34342f; color:#a5a49d; }}
    td {{ border-color:#2b2b28; }}
    .mode, .undo code {{ background:#2f2f2b; color:#c9c8c1; }}
  }}
</style></head><body><div class="wrap">
<h1>Порядок в файлах</h1>
<p class="sub">{root}<br><span class="mode">{mode}</span> · {stamp}</p>
{undo}
<div class="cards">
  <div class="card"><div class="v">{n_files}</div><div class="k">файлов</div></div>
  <div class="card"><div class="v">{total}</div><div class="k">общий объём</div></div>
  <div class="card"><div class="v">{n_plan}</div><div class="k">к перемещению</div></div>
  <div class="card"><div class="v">{n_junk}</div><div class="k">мусор ({junk_size})</div></div>
  <div class="card"><div class="v">{n_old}</div><div class="k">старьё &gt; {days} дн.</div></div>
  <div class="card"><div class="v">{n_empty}</div><div class="k">пустых папок</div></div>
</div>

<h2>Что где лежит</h2>
<table><tr><th>Категория</th><th class="n">Файлов</th><th class="n">Объём</th><th></th></tr>{rows_cat}</table>

<h2>План перемещений</h2>
<table><tr><th>Откуда</th><th></th><th>Куда</th><th>Причина</th></tr>{rows_plan}</table>

<h2>Мусор</h2>
<table><tr><th>Файл</th><th>Почему мусор</th><th class="n">Размер</th></tr>{rows_junk}</table>

<h2>Старьё</h2>
<table><tr><th>Файл</th><th class="n">Размер</th><th class="n">Не менялся</th></tr>{rows_old}</table>

<footer>Порядок v{ver} · утилита ничего не удаляет: мусор переезжает в папку «{junkdir}», решение об удалении всегда за вами.</footer>
</div></body></html>"""

    doc = doc.format(
        root=e(str(root)), mode=e(mode), stamp=datetime.now().strftime("%d.%m.%Y %H:%M"),
        undo=undo_line,
        n_files=len(items), total=e(human_size(total_size)), n_plan=len(plan),
        n_junk=len(junk), junk_size=e(human_size(sum(i["size"] for i in junk))),
        n_old=len(old), days=args.old_days, n_empty=len(empty_dirs),
        rows_cat=rows_cat, rows_plan=rows_plan, rows_junk=rows_junk, rows_old=rows_old,
        ver=VERSION, junkdir=e(JUNK_DIR),
    )
    out.write_text(doc, encoding="utf-8")
    return out


# --------------------------------------------------------------------------
# Применение и откат
# --------------------------------------------------------------------------

def apply_plan(plan, empty_dirs, args):
    root = args.folder
    journal = {
        "version": VERSION,
        "created": datetime.now().isoformat(timespec="seconds"),
        "root": str(root),
        "moves": [],
        "removed_dirs": [],
    }
    errors = []
    done = 0
    for it, dst, reason in plan:
        src = it["path"]
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            final = unique_path(dst)
            shutil.move(str(src), str(final))
            journal["moves"].append({"src": str(src), "dst": str(final)})
            done += 1
        except Exception as ex:
            errors.append("%s: %s" % (src, ex))

    if args.remove_empty_dirs:
        # несколько проходов: папка могла опустеть после удаления вложенной
        for _ in range(10):
            found = find_empty_dirs(root, args.recursive) or empty_dirs
            removed_now = 0
            for d in found:
                try:
                    if d.exists() and not any(d.iterdir()):
                        d.rmdir()
                        journal["removed_dirs"].append(str(d))
                        removed_now += 1
                except Exception as ex:
                    errors.append("%s: %s" % (d, ex))
            empty_dirs = []
            if not removed_now:
                break

    meta = root / META_DIR
    meta.mkdir(parents=True, exist_ok=True)
    jpath = meta / ("журнал-%s.json" % now_stamp())
    jpath.write_text(json.dumps(journal, ensure_ascii=False, indent=2), encoding="utf-8")

    print("  Перемещено файлов: %d" % done)
    if journal["removed_dirs"]:
        print("  Удалено пустых папок: %d" % len(journal["removed_dirs"]))
    if errors:
        print("  Ошибок: %d" % len(errors))
        for er in errors[:10]:
            print("     " + er)
    print("  Журнал: %s" % jpath)
    print("  Откат:  python %s --undo \"%s\"" % (Path(sys.argv[0]).name, jpath))
    return jpath


def undo(journal_path: Path):
    data = json.loads(Path(journal_path).read_text(encoding="utf-8"))
    restored, errors = 0, []
    for mv in reversed(data.get("moves", [])):
        src, dst = Path(mv["src"]), Path(mv["dst"])
        if not dst.exists():
            errors.append("не найден: %s" % dst)
            continue
        try:
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(unique_path(src)))
            restored += 1
        except Exception as ex:
            errors.append("%s: %s" % (dst, ex))
    for d in data.get("removed_dirs", []):
        try:
            Path(d).mkdir(parents=True, exist_ok=True)
        except Exception as ex:
            errors.append("%s: %s" % (d, ex))

    # подчистить опустевшие папки-категории
    root = Path(data["root"])
    for name in sorted(MANAGED_DIRS - {META_DIR}):
        p = root / name
        if p.exists():
            for sub in sorted(p.rglob("*"), key=lambda x: -len(x.parts)):
                if sub.is_dir():
                    try:
                        sub.rmdir()
                    except OSError:
                        pass
            try:
                p.rmdir()
            except OSError:
                pass

    print("  Возвращено на место: %d файл(ов)" % restored)
    if errors:
        print("  Проблем: %d" % len(errors))
        for er in errors[:10]:
            print("     " + er)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="poryadok",
        description="Порядок — наводит порядок в папке: раскладывает по типам, "
                    "находит мусор и старьё. По умолчанию ничего не меняет.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Примеры:
  python poryadok.py ~/Downloads                     показать план и отчёт
  python poryadok.py ~/Downloads --apply             разложить файлы
  python poryadok.py ~/Downloads --apply --recursive --archive-old
  python poryadok.py --undo "~/Downloads/_poryadok/журнал-....json"
""")
    ap.add_argument("folder", nargs="?", type=Path, help="папка, в которой наводим порядок")
    ap.add_argument("--apply", action="store_true",
                    help="действительно перемещать файлы (без флага — только предпросмотр)")
    ap.add_argument("--recursive", "-r", action="store_true",
                    help="обходить вложенные папки (по умолчанию только верхний уровень)")
    ap.add_argument("--by-date", action="store_true",
                    help="внутри категорий раскладывать ещё и по годам")
    ap.add_argument("--old-days", type=int, default=365, metavar="N",
                    help="сколько дней без изменений считать «старьём» (по умолчанию 365)")
    ap.add_argument("--archive-old", action="store_true",
                    help="старые файлы переносить в %s/ГОД/Категория" % ARCHIVE_DIR)
    ap.add_argument("--no-junk", action="store_true",
                    help="не трогать мусор, только показать его в отчёте")
    ap.add_argument("--remove-empty-dirs", action="store_true",
                    help="удалять пустые папки (только вместе с --apply и --recursive)")
    ap.add_argument("--include-hidden", action="store_true",
                    help="учитывать скрытые файлы и папки")
    ap.add_argument("--no-report", action="store_true", help="не создавать HTML-отчёт")
    ap.add_argument("--verbose", "-v", action="store_true", help="показать план целиком")
    ap.add_argument("--undo", metavar="ЖУРНАЛ", type=Path, help="откатить запуск по файлу журнала")
    ap.add_argument("--version", action="version", version="Порядок " + VERSION)
    args = ap.parse_args(argv)

    if args.undo:
        jp = args.undo.expanduser()
        if not jp.is_file():
            ap.error("журнал не найден: %s" % jp)
        print("\n  Откат по журналу %s" % jp)
        undo(jp)
        print()
        return 0

    if not args.folder:
        ap.error("укажите папку (или --undo ЖУРНАЛ). Подсказка: python poryadok.py --help")

    args.folder = args.folder.expanduser().resolve()
    if not args.folder.is_dir():
        ap.error("это не папка: %s" % args.folder)

    home = Path.home().resolve()
    if args.folder == home or args.folder == Path(args.folder.anchor):
        ap.error("работать со всей домашней папкой или корнем диска слишком рискованно — "
                 "укажите папку внутри, например ~/Downloads")

    items = scan(args)
    if not items:
        print("\n  В папке %s нечего разбирать.\n" % args.folder)
        return 0

    empty_dirs = find_empty_dirs(args.folder, args.recursive)
    plan = build_plan(items, args)

    console_report(items, plan, empty_dirs, args)

    journal_name = None
    if args.apply:
        if not plan and not (args.remove_empty_dirs and empty_dirs):
            print("  Делать нечего — уже порядок.\n")
        else:
            jp = apply_plan(plan, empty_dirs, args)
            journal_name = str(jp)
    else:
        print("  Ничего не изменено. Чтобы применить план, добавьте --apply")

    if not args.no_report:
        rep = write_html_report(items, plan, empty_dirs, args, journal_name)
        print("  Отчёт: %s" % rep)
    print()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n  Прервано.\n")
        sys.exit(130)
