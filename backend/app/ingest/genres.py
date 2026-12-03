"""Map a book to ONE genre from a small fixed taxonomy, so the genre folders stay tidy.

Classifier stages, cheapest and most reliable first:
1. Title words: study and technology books ("Python", "SQL part-1", "IELTS", "For Dummies")
   go to Education; subtitles like "A Dark Romance" or "A Thriller" name their genre.
2. Rules: match Open Library subject tags against keyword lists (whole words only).
3. Zero-shot by embeddings: compare the book's description (or a passage of its text) to a
   short description of each genre and take the closest. No LLM call, runs locally.
"""
from __future__ import annotations

import re

import numpy as np

GENRES: dict[str, dict] = {
    "Education": {
        "keywords": ["computer", "computers", "programming", "software", "data processing", "database",
                     "databases", "data mining", "machine learning", "artificial intelligence", "algorithms",
                     "mathematics", "algebra", "calculus", "study guides", "examinations", "textbooks",
                     "language", "grammar", "vocabulary", "engineering", "internet", "computer networks",
                     "information technology", "spreadsheets", "sql", "python", "java", "web sites",
                     "problems, exercises", "computer science", "computer security", "accounting"],
        "about": "a textbook, study guide, course notes or technical book teaching programming, computers, "
                 "data, artificial intelligence, mathematics, languages or exam preparation",
    },
    "Romance": {
        "keywords": ["romance", "love stories", "romantic"],
        "about": "a love story about two people falling in love, relationships, romance",
    },
    "Thriller & Suspense": {
        "keywords": ["thriller", "thrillers", "suspense", "psychological fiction", "psychological"],
        "about": "a tense suspense thriller with danger, secrets, a killer or a conspiracy",
    },
    "Mystery & Crime": {
        "keywords": ["mystery", "detective", "crime", "murder"],
        "about": "a detective solving a murder or crime mystery, clues and investigation",
    },
    "Fantasy": {
        "keywords": ["fantasy", "magic", "dragons", "fairy", "fairies"],
        "about": "a fantasy world with magic, kingdoms, quests and mythical creatures",
    },
    "Science Fiction": {
        "keywords": ["science fiction", "space", "dystopia", "time travel"],
        "about": "science fiction about the future, space travel, technology or dystopia",
    },
    "Horror": {
        "keywords": ["horror", "ghost", "ghosts", "supernatural", "vampires"],
        "about": "a horror story with ghosts, monsters or supernatural terror",
    },
    "Self-help": {
        "keywords": ["self-help", "self-actualization", "self-realization", "success", "habits",
                     "personal development", "motivation", "conduct of life", "interpersonal relations"],
        "about": "a self-help book with advice on habits, mindset, productivity and personal growth",
    },
    "Business & Finance": {
        "keywords": ["business", "finance", "economics", "management", "investing", "entrepreneurship"],
        "about": "a nonfiction book about business, money, investing or leadership",
    },
    "Biography & Memoir": {
        "keywords": ["biography", "autobiography", "memoir", "memoirs"],
        "about": "the true life story of a real person, a biography or memoir",
    },
    "Literary Fiction": {
        "keywords": ["fiction", "literary", "classics", "domestic fiction", "novel"],
        "about": "literary fiction about family, society and the inner lives of characters",
    },
    "Nonfiction": {
        "keywords": ["history", "science", "psychology", "philosophy", "nonfiction", "politics",
                     "social conditions", "religion", "medicine"],
        "about": "a nonfiction book explaining history, science, psychology or ideas",
    },
}

FICTION = ["Romance", "Thriller & Suspense", "Mystery & Crime", "Fantasy", "Science Fiction",
           "Horror", "Literary Fiction"]
NONFICTION = ["Self-help", "Education", "Business & Finance", "Biography & Memoir", "Nonfiction"]

# Study and technology books are recognised from the title alone: their files rarely have
# good metadata, and words like these don't name novels.
_EDUCATION_TITLE = re.compile(
    r"(?<![\w])(python|java|javascript|c\+\+|cpp|php|mysql|sql|html5?|css|linux|android|mongodb|"
    r"oracle database|git|aws|kubernet\w*|docker|gen ?ai|generative ai|llms?|rag|nlp|mcp|langchain|"
    r"langgraph|gai|agentic|ai agents?|multi[ _-]?agents?|ai|artificia\w* intelligence|machine learning|"
    r"deep learning|data science|data structures?|dsa|algorithms?|databases?|database management|"
    r"blockchain|programming|transformer architecture|vector db|system design|systems design|computer|"
    r"hacking|hack|hacker|ethical hacker|ceh|ccna|password cracking|excel|office 20\d\d|outlook 20\d\d|"
    r"access 20\d\d|sql server|blender|vba|notes for professionals|interview|mcqs?|exam|"
    r"practice problems|practice questions|ielts|grammar|vocabulary|dictionary|korean|hangeul|"
    r"french for|english grammar|algebra|calculus|math|accounting|recruitment|campusrecruitment\w*|"
    r"guardrails?|technology|primer|let us c|for dummies|critical thinking|resumes?)(?![\w+])",
    re.I,
)
_FICTION_TITLE = [  # subtitle words that publishers put on genre fiction
    ("Horror", re.compile(r"\bhorror\b", re.I)),
    ("Romance", re.compile(r"\bromance\b", re.I)),
    ("Thriller & Suspense", re.compile(r"\b(thriller|suspense)\b", re.I)),
    ("Mystery & Crime", re.compile(r"\b(mystery|detective|murder)\b", re.I)),
]

HANDWRITTEN = "Handwritten Notes"  # set from the file itself (image-only PDF), not by these rules

_ORDER = list(GENRES)
_genre_vecs: np.ndarray | None = None


def _has(text: str, keyword: str) -> bool:
    return re.search(rf"\b{re.escape(keyword)}\b", text) is not None


def from_title(title: str | None) -> str | None:
    if not title:
        return None
    t = re.sub(r"[_+]", " ", title).replace("c  ", "c++ ")
    if _EDUCATION_TITLE.search(title) or _EDUCATION_TITLE.search(t):
        return "Education"
    for name, pattern in _FICTION_TITLE:
        if pattern.search(title):
            return name
    return None


def from_subjects(subjects: list[str]) -> str | None:
    """Rules on Open Library subject tags. Whole words only, so "Nonfiction" is not "fiction"."""
    text = " | ".join(s.lower() for s in subjects)
    if not text:
        return None
    nonfiction = _has(text, "nonfiction") or _has(text, "non-fiction")
    fiction = not nonfiction and (_has(text, "fiction") or _has(text, "novel"))
    for name in (FICTION if fiction else NONFICTION + FICTION):
        if any(_has(text, k) for k in GENRES[name]["keywords"]):
            return name
    return None


def from_description(description: str) -> str | None:
    """Zero-shot: nearest genre description in embedding space."""
    global _genre_vecs
    if not description or len(description.split()) < 15:
        return None
    from ..search.embeddings import embed_documents

    if _genre_vecs is None:
        _genre_vecs = embed_documents([GENRES[g]["about"] for g in _ORDER])
    vec = embed_documents([description[:2000]])[0]
    scores = _genre_vecs @ vec
    best = int(np.argmax(scores))
    return _ORDER[best] if scores[best] > 0.45 else None


def classify(subjects: list[str], description: str | None, title: str | None = None,
             sample: str | None = None) -> str:
    """`sample` is a passage of the book's own text, used when there's no description."""
    return (
        from_title(title)
        or from_subjects(subjects)
        or from_description(description or "")
        or from_description(sample or "")
        or "Uncategorized"
    )
