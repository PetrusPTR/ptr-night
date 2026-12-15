#!/usr/bin/env python3
"""Нічний прогрів кешу ptr.com.ua.

Завантажує карти сайту (ua + ru), збирає всі URL і по черзі відкриває їх,
щоб сторінки потрапили в кеш сервера. Нічого на сайті не змінює.
"""
import os
import random
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

SITEMAPS = [
    "https://ptr.com.ua/branched-sitemap.xml",
    "https://ptr.com.ua/ru-branched-sitemap.xml",
]
WORKERS = int(os.environ.get("WORKERS", "3"))
PAUSE = float(os.environ.get("PAUSE", "0.15"))      # пауза між запитами в потоці, с
TIMEOUT = 30
MAX_SECONDS = int(os.environ.get("MAX_SECONDS", str(3 * 3600)))
UA = "Mozilla/5.0 (compatible; PTR-cache-warmer/1.0; +https://ptr.com.ua)"

LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = r.read()
        return r.status, body, time.time() - t0


def collect_urls():
    seen_maps, pages = set(), []
    queue = list(SITEMAPS)
    while queue:
        sm = queue.pop(0)
        if sm in seen_maps:
            continue
        seen_maps.add(sm)
        try:
            _, body, _ = get(sm)
        except Exception as e:  # noqa: BLE001
            print(f"! sitemap {sm}: {e}")
            continue
        text = body.decode("utf-8", "replace")
        locs = LOC_RE.findall(text)
        if "<sitemapindex" in text:
            queue.extend(locs)
        else:
            pages.extend(locs)
    # без дублікатів, зі збереженням порядку
    pages = list(dict.fromkeys(u.replace("&amp;", "&") for u in pages))
    return pages


def priority(url):
    path = urlparse(url).path.strip("/")
    if path in ("", "ua", "ru"):
        return 0
    if "blog" in path or "route=octemplates/blog" in url:
        return 3
    depth = path.count("/")
    # категорії/бренди зазвичай коротші за товари
    return 1 if depth <= 2 and "product_id" not in url else 2


def main():
    start = time.time()
    urls = collect_urls()
    if not urls:
        print("Не вдалося зібрати URL із карт сайту")
        sys.exit(1)
    urls.sort(key=priority)
    print(f"URL до прогріву: {len(urls)}")

    lock = threading.Lock()
    stats = {"done": 0, "err": 0, "err5xx": 0, "time": 0.0, "streak": 0}
    stop = threading.Event()

    def work(url):
        if stop.is_set() or time.time() - start > MAX_SECONDS:
            stop.set()
            return
        try:
            status, _, dt = get(url)
            with lock:
                stats["done"] += 1
                stats["time"] += dt
                stats["streak"] = 0
        except urllib.error.HTTPError as e:
            with lock:
                stats["err"] += 1
                stats["streak"] += 1
                if e.code >= 500:
                    stats["err5xx"] += 1
        except Exception:  # noqa: BLE001
            with lock:
                stats["err"] += 1
                stats["streak"] += 1
        with lock:
            n = stats["done"] + stats["err"]
            if n % 500 == 0:
                print(f"  {n}/{len(urls)}  помилок {stats['err']}")
            # масові 5xx — сайт лежить, зупиняємось
            if n >= 100 and stats["err5xx"] / n > 0.3:
                stop.set()
            # хостинг почав блокувати — зупиняємось, щоб не отримати бан
            if stats["streak"] >= 50:
                print("50 помилок поспіль — хостинг обмежує запити, зупиняюсь")
                stop.set()
        time.sleep(PAUSE + random.random() * 0.05)

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        list(ex.map(work, urls))

    total = stats["done"] + stats["err"]
    avg = stats["time"] / stats["done"] if stats["done"] else 0
    err_pct = 100 * stats["err"] / total if total else 0
    mins = (time.time() - start) / 60
    summary = (
        f"Прогріто {stats['done']} з {len(urls)} сторінок за {mins:.0f} хв; "
        f"середній час відповіді {avg:.2f} с; помилок {stats['err']} ({err_pct:.1f}%)"
        + ("; ЗУПИНЕНО: масові 5xx або ліміт часу" if stop.is_set() else "")
    )
    print(summary)
    gh_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if gh_summary:
        with open(gh_summary, "a", encoding="utf-8") as f:
            f.write(summary + "\n")
    # помилка воркфлоу => GitHub надішле лист власнику
    if err_pct > 10 or stats["done"] == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
