#!/usr/bin/env python3
"""Sanitize a raw listBooks export into public data/books.json.

Usage:
    python3 scripts/sanitize_books.py <raw_listbooks.json> [output_path]
    python3 scripts/sanitize_books.py <raw_listbooks.json> [output_path] --no-cover-lookup

output_path defaults to data/books.json relative to the repo root
(the parent directory of this script's folder).

Privacy: an allowlist of public bibliographic and deep-dive
(詳盡解說) fields is kept; every other key is dropped. Keys that
look like private reading-state /
private rating / private notes fields are explicitly rejected even
if they somehow match the allowlist. Cover URLs are kept only when
they are plain public http(s) URLs (no signed/private/internal URLs).

When the export's cover is internal/missing, a public cover is resolved
and verified over the network, in order: Open Library by ISBN
(?default=false, so a missing cover 404s instead of returning a
placeholder), Google Books thumbnail by ISBN (only when the returned
volume's industryIdentifiers match the ISBN), then a cover derived
from a books.com.tw / kingstone.com.tw product id in sourceUrl.
A candidate is kept only if it loads as a non-trivial image.
Previously verified covers already in the output file are preserved
(matched by ISBN, then title) when resolution finds nothing, so
manually verified covers survive daily syncs. Pass --no-cover-lookup
to skip all network lookups (offline tests); preservation still applies.
"""
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlparse
from zoneinfo import ZoneInfo

# Canonical public field -> accepted input key names (camelCase / snake_case).
PUBLIC_FIELDS = {
    "id": ("id",),
    "title": ("title",),
    "subtitle": ("subtitle",),
    "author": ("author",),
    "translator": ("translator",),
    "publisher": ("publisher",),
    "publishYear": ("publishYear", "publish_year", "year"),
    "isbn": ("isbn",),
    "pages": ("pages", "pageCount", "page_count"),
    "language": ("language",),
    "rating": ("rating",),
    "ratingScale": ("ratingScale", "rating_scale"),
    "ratingSource": ("ratingSource", "rating_source"),
    "ratingCount": ("ratingCount", "rating_count"),
    "tags": ("tags",),
    "ageRange": ("ageRange", "age_range", "suitableAge", "suitable_age"),
    "summary": ("summary", "synopsis", "description"),
    "outline": ("outline", "chapters", "contents"),
    "deepDive": ("deepDive", "deep_dive"),
    "theories": ("theories",),
    "coverUrl": ("coverUrl", "cover_url", "cover"),
    "sourceUrl": ("sourceUrl", "source_url"),
}

THEORY_FIELDS = {
    "name": ("name", "title"),
    "explanation": ("explanation", "description", "theory"),
    "whyItWorks": ("whyItWorks", "why_it_works", "principle"),
    "steps": ("steps", "practiceSteps", "practice_steps"),
    "example": ("example", "practiceExample", "practice_example"),
    "scripts": ("scripts", "sampleDialogue", "sample_dialogue", "dialogue"),
    "pitfalls": ("pitfalls", "commonMisuse", "common_misuse", "misuse"),
    "ageGuide": ("ageGuide", "age_guide", "ageAdjustments", "age_adjustments"),
    "practice": ("practice", "smallExercise", "small_exercise", "exercise"),
    "signs": ("signs", "signsWorking", "signs_working"),
}
THEORY_LIST_FIELDS = {"steps", "scripts", "pitfalls"}

# Deep-dive (詳盡解說) book-level fields. String fields and list-of-object
# fields are allowlisted separately; anything else inside deepDive is dropped.
DEEP_DIVE_STRING_FIELDS = {
    "coreIdea": ("coreIdea", "core_idea", "coreThesis", "core_thesis"),
    "whoFor": ("whoFor", "who_for", "suitableParents", "suitable_parents"),
    "readingGuide": ("readingGuide", "reading_guide"),
    "cautions": ("cautions", "caution", "warnings"),
}
DEEP_DIVE_LIST_FIELDS = {
    "chapterGuide": {
        "names": ("chapterGuide", "chapter_guide"),
        "item_string_fields": {
            "title": ("title", "chapter", "name"),
            "summary": ("summary", "description"),
        },
        "item_list_fields": {
            "keyPoints": ("keyPoints", "key_points", "points"),
        },
    },
    "actionPlan": {
        "names": ("actionPlan", "action_plan", "practicePlan", "practice_plan"),
        "item_string_fields": {
            "title": ("title", "name", "step"),
            "detail": ("detail", "description", "content"),
        },
        "item_list_fields": {},
    },
    "faqs": {
        "names": ("faqs", "faq", "commonQuestions", "common_questions"),
        "item_string_fields": {
            "question": ("question", "q"),
            "answer": ("answer", "a"),
        },
        "item_list_fields": {},
    },
}

# Keys matching any of these patterns are private and always stripped.
PRIVATE_KEY_RE = re.compile(
    r"(mark|personal|my[_-]?rating|user[_-]?rating|want|read[_-]?status|"
    r"^status$|reading[_-]?state|notes?|private|owner)",
    re.IGNORECASE,
)

SIGNED_PARAM_RE = re.compile(
    r"(token|signature|sig|expires|expiry|key|auth|credential|session|policy)",
    re.IGNORECASE,
)
PRIVATE_HOST_RE = re.compile(
    r"(^|\.)(localhost|local|internal|intranet)$|muse\.ai$|hatch",
    re.IGNORECASE,
)


def unwrap_books(data):
    """Find the book list inside common wrapper shapes."""
    if isinstance(data, list):
        return data
    if isinstance(data, str):
        try:
            return unwrap_books(json.loads(data))
        except (ValueError, TypeError):
            return []
    if isinstance(data, dict):
        for key in ("books", "items", "results", "data", "result", "output"):
            if key in data:
                found = unwrap_books(data[key])
                if found:
                    return found
        content = data.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    found = unwrap_books(part["text"])
                    if found:
                        return found
                else:
                    found = unwrap_books(part)
                    if found:
                        return found
        elif isinstance(content, str):
            return unwrap_books(content)
    return []


def as_str_list(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, (str, int, float)) and str(v).strip()]
    return []


def public_cover_url(value):
    """Keep only plain public http(s) cover URLs; otherwise None."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    host = parsed.hostname or ""
    if PRIVATE_HOST_RE.search(host):
        return None
    for name, _ in parse_qsl(parsed.query):
        if SIGNED_PARAM_RE.search(name):
            return None
    return url


_GOOGLE_BOOKS_BLOCKED = False


def _clean_isbn(value):
    if not isinstance(value, (str, int)):
        return None
    isbn = re.sub(r"[^0-9Xx]", "", str(value)).upper()
    return isbn if len(isbn) in (10, 13) else None


def _fetch(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (cover lookup)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.headers.get_content_type(), resp.read()


def _is_image(content_type, data):
    if len(data) < 2000:
        return False
    if content_type and content_type.startswith("image/"):
        return True
    # Some CDNs serve JPEGs as application/octet-stream; check magic bytes.
    return data[:3] == b"\xff\xd8\xff" or data[:4] == b"\x89PNG" or data[:4] == b"RIFF"


def _verified_image_url(url):
    if not public_cover_url(url):
        return None
    try:
        status, content_type, data = _fetch(url)
    except Exception:
        return None
    return url if status == 200 and _is_image(content_type, data) else None


def _google_books_cover(isbn):
    global _GOOGLE_BOOKS_BLOCKED
    if _GOOGLE_BOOKS_BLOCKED:
        return None
    try:
        status, _, data = _fetch(
            f"https://www.googleapis.com/books/v1/volumes?q=isbn:{isbn}"
        )
        payload = json.loads(data.decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:  # rate-limited: stop asking for this run
            _GOOGLE_BOOKS_BLOCKED = True
        return None
    except Exception:
        return None
    for item in payload.get("items") or []:
        info = item.get("volumeInfo") or {}
        ids = {
            _clean_isbn(i.get("identifier"))
            for i in info.get("industryIdentifiers") or []
        }
        if isbn not in ids:
            continue
        links = info.get("imageLinks") or {}
        thumb = links.get("thumbnail") or links.get("smallThumbnail")
        if thumb:
            return _verified_image_url(thumb.replace("http://", "https://", 1))
    return None


def _source_derived_cover(source_url):
    if not isinstance(source_url, str):
        return None
    m = re.search(r"books\.com\.tw/products/(\d{10})", source_url)
    if m:
        pid = m.group(1)
        return _verified_image_url(
            "https://im1.book.com.tw/image/getImage?i=https://www.books.com.tw/img/"
            f"{pid[:3]}/{pid[3:6]}/{pid[6:8]}/{pid}.jpg&v=1&w=348&h=348"
        )
    m = re.search(r"kingstone\.com\.tw/basic/(\d{13})", source_url)
    if m:
        pid = m.group(1)
        return _verified_image_url(
            f"https://cdn.kingstone.com.tw/book/images/product/{pid[:5]}/{pid}/{pid}b.jpg"
        )
    return None


def resolve_cover(book):
    """Find a verified public cover for a sanitized book, or None."""
    isbn = _clean_isbn(book.get("isbn"))
    if isbn:
        url = _verified_image_url(
            f"https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false"
        )
        if url:
            return url
        url = _google_books_cover(isbn)
        if url:
            return url
    return _source_derived_cover(book.get("sourceUrl"))


def preserved_covers(out_path):
    """Previously verified covers in the existing output, by ISBN/title."""
    by_isbn, by_title = {}, {}
    try:
        existing = json.loads(Path(out_path).read_text(encoding="utf-8"))
    except Exception:
        return by_isbn, by_title
    for book in unwrap_books(existing):
        if not isinstance(book, dict):
            continue
        cover = public_cover_url(book.get("coverUrl"))
        if not cover:
            continue
        isbn = _clean_isbn(book.get("isbn"))
        if isbn:
            by_isbn[isbn] = cover
        if book.get("title"):
            by_title[str(book["title"]).strip()] = cover
    return by_isbn, by_title


def _pick_string(raw, names):
    for name in names:
        if name in raw and not PRIVATE_KEY_RE.search(name):
            val = raw[name]
            if isinstance(val, str):
                return val.strip() or None
            if val is not None:
                return str(val)
            return None
    return None


def sanitize_theory(raw):
    if not isinstance(raw, dict):
        return None
    out = {}
    for canonical, names in THEORY_FIELDS.items():
        if canonical in THEORY_LIST_FIELDS:
            value = []
            for name in names:
                if name in raw and not PRIVATE_KEY_RE.search(name):
                    value = as_str_list(raw[name])
                    break
            if value:
                out[canonical] = value
        else:
            value = _pick_string(raw, names)
            if value:
                out[canonical] = value
    return out or None


def sanitize_deep_dive(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    out = {}
    for canonical, names in DEEP_DIVE_STRING_FIELDS.items():
        value = _pick_string(raw, names)
        if value:
            out[canonical] = value
    for canonical, spec in DEEP_DIVE_LIST_FIELDS.items():
        items = None
        for name in spec["names"]:
            if name in raw and not PRIVATE_KEY_RE.search(name):
                items = raw[name]
                break
        if isinstance(items, str):
            try:
                items = json.loads(items)
            except ValueError:
                items = []
        cleaned = []
        for item in items or []:
            if isinstance(item, str):
                if item.strip():
                    cleaned.append({"title": item.strip()})
                continue
            if not isinstance(item, dict):
                continue
            entry = {}
            for field, names in spec["item_string_fields"].items():
                value = _pick_string(item, names)
                if value:
                    entry[field] = value
            for field, names in spec["item_list_fields"].items():
                for name in names:
                    if name in item and not PRIVATE_KEY_RE.search(name):
                        value = as_str_list(item[name])
                        if value:
                            entry[field] = value
                        break
            if entry:
                cleaned.append(entry)
        if cleaned:
            out[canonical] = cleaned
    # Keep a stable, readable field order in the output JSON.
    order = ("coreIdea", "whoFor", "readingGuide", "chapterGuide",
             "actionPlan", "faqs", "cautions")
    return {k: out[k] for k in order if k in out} or None


def sanitize_book(raw):
    if not isinstance(raw, dict):
        return None
    book = {}
    for canonical, names in PUBLIC_FIELDS.items():
        value = None
        for name in names:
            if name in raw and not PRIVATE_KEY_RE.search(name):
                value = raw[name]
                break
        if canonical in ("tags", "outline"):
            value = as_str_list(value)
        elif canonical == "deepDive":
            value = sanitize_deep_dive(value)
        elif canonical == "theories":
            items = value
            if isinstance(items, str):
                try:
                    items = json.loads(items)
                except ValueError:
                    items = []
            value = [t for t in (sanitize_theory(i) for i in items or []) if t]
        elif canonical == "coverUrl":
            value = public_cover_url(value)
        book[canonical] = value
    if not book.get("title"):
        return None
    return book


def rating_key(book):
    rating, scale = book.get("rating"), book.get("ratingScale")
    if isinstance(rating, (int, float)) and isinstance(scale, (int, float)) and scale:
        return rating / scale
    return -1


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0 if len(argv) >= 2 else 2
    args = [a for a in argv[1:] if a != "--no-cover-lookup"]
    cover_lookup = "--no-cover-lookup" not in argv
    raw_path = Path(args[0])
    repo_root = Path(__file__).resolve().parent.parent
    out_path = Path(args[1]) if len(args) > 1 else repo_root / "data" / "books.json"

    with raw_path.open(encoding="utf-8") as f:
        raw = json.load(f)

    books = [b for b in (sanitize_book(r) for r in unwrap_books(raw)) if b]
    by_isbn, by_title = preserved_covers(out_path)
    for book in books:
        if book.get("coverUrl"):
            continue
        if cover_lookup:
            book["coverUrl"] = resolve_cover(book)
        if not book.get("coverUrl"):
            isbn = _clean_isbn(book.get("isbn"))
            book["coverUrl"] = (by_isbn.get(isbn) if isbn else None) or by_title.get(
                str(book.get("title") or "").strip()
            )
    books.sort(key=rating_key, reverse=True)

    payload = {
        "generated_at": datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT"),
        "books": books,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")

    covers = sum(1 for b in books if b.get("coverUrl"))
    print(f"books: {len(books)}")
    print(f"covers: {covers}")
    print(f"wrote: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
