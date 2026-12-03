"""Clean up the title and author that come out of book files.

PDF/EPUB metadata is often junk: "Microsoft Word - notes.doc", "user", "GoalKicker.com",
"Copier User", a publisher instead of a person, or title and author swapped. These helpers
decide what to trust, so the Authors view only lists real people.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

# Words that never appear in a person's name but often in junk "author" fields.
_JUNK_AUTHOR = re.compile(
    r"publication|publish|\bpress\b|books?\b|\.com|\.net|\.org|www|copyright|content|"
    r"\buser\b|\bdefault\b|\badmin\b|\bowner\b|microsoft|adobe|amazon|consultancy|\bltd\b|\binc\b|"
    r"univers|association|institute|academy|edition|\bed\b|learning|languages?|ielts|cambridge|"
    r"esol|unknown|anonymous|\bnana\b|\bcopier\b|\bpdf\b|computer|architecture|system|interview|"
    r"generative|guide|design|\bai\b|series|volume",
    re.I,
)
# Words that show a string is a title, not a name.
_TITLE_WORDS = {
    "the", "of", "and", "for", "in", "a", "an", "to", "on", "with", "how", "what", "why", "is",
    "my", "your", "from", "at", "by", "notes", "book", "guide", "edition", "ed", "vol", "part",
    "dummies", "introduction", "complete", "girl", "life", "night", "murder", "one", "days",
    "skills", "reading", "writing", "speaking", "listening", "practice", "questions", "answers",
    "stories", "notes", "tutorial", "course", "basics", "beginners", "advanced", "handbook",
    "workbook", "trainer", "academic", "general", "solved", "part", "chapter", "unit", "lessons",
}

_JUNK_TITLE = re.compile(
    r"^microsoft word|\.(docx?|pdf|epub|iba|aspx)\b|^pdf printing|^untitled|^\d{6,}|^document\d*$", re.I
)


def is_junk_title(title: str | None) -> bool:
    return not title or len(title.strip()) < 2 or bool(_JUNK_TITLE.search(title.strip()))


def looks_like_name(text: str | None) -> bool:
    """'Chetan Bhagat', 'J. T. Ellison', 'Hanya Yanagihara' -> True; titles and publishers -> False."""
    if not text:
        return False
    tokens = text.replace(",", " ").split()
    if not 2 <= len(tokens) <= 5:
        return False
    if any(re.search(r"\d", t) for t in tokens):
        return False
    if any(t.lower() in _TITLE_WORDS for t in tokens if not t.endswith(".")):  # "A. J. Finn" is fine
        return False
    if _JUNK_AUTHOR.search(text):
        return False
    return all(re.fullmatch(r"[^\W\d_][\w'’.\-]*", t) for t in tokens)


def _one_name(raw: str) -> str | None:
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", raw)            # (Author), (R/SP/Sec)
    s = re.split(r"[#|/•·�]|\bccie\b", s, flags=re.I)[0]  # cut at certification junk
    s = re.sub(r"^\s*by\s+", "", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" ,;:-")
    s = re.sub(r"(?<=\w{2})\.$", "", s).strip()           # trailing full stop, but keep "Stephen R."
    if s.count(",") == 1:                                # "Patterson, James" -> "James Patterson"
        last, first = [p.strip() for p in s.split(",")]
        if first and last and len(last.split()) == 1:
            s = f"{first} {last}"
    if not looks_like_name(s):
        return None
    # "chetan bhagat" / "DAN BROWN" -> "Chetan Bhagat"
    if s.islower() or s.isupper():
        s = " ".join(w.capitalize() for w in s.split())
    return s


def clean_author(raw: str | None) -> str | None:
    """Return a tidy person name (or 'A and B'), or None when the field isn't a real author."""
    if not raw or not raw.strip():
        return None
    parts = re.split(r";|\s+&\s+|\s+and\s+|\s+Ł\s+", raw)
    expanded = []
    for p in parts:                                    # "A B, C D" is two people; "Last, First" is one
        bits = [b.strip() for b in p.split(",")]
        if len(bits) >= 2 and all(len(b.split()) >= 2 for b in bits if b):
            expanded += bits
        else:
            expanded.append(p)
    parts = expanded
    names = [n for n in (_one_name(p) for p in parts if p.strip()) if n]
    names = list(dict.fromkeys(names))
    if not names:
        return None
    return names[0] if len(names) == 1 else " and ".join(names[:3])


def clean_title(raw: str) -> str:
    s = re.sub(r"[®™�]", "", raw)
    return re.sub(r"\s+", " ", s).strip()


def normalize_title(title: str) -> str:
    """For comparing titles: drop subtitles, series info, punctuation, case."""
    t = title.lower()
    t = re.split(r"[:(\[]", t)[0]
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def title_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize_title(a), normalize_title(b)).ratio()


def same_person(a: str | None, b: str | None) -> bool:
    """Do two author strings share a surname-like token? ('Patterson, James' vs 'James Patterson')."""
    if not a or not b:
        return False
    ta = {w for w in re.findall(r"[a-z]{3,}", a.lower())}
    tb = {w for w in re.findall(r"[a-z]{3,}", b.lower())}
    return bool(ta & tb)
