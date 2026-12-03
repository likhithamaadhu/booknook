"""Find the main characters of a book with spaCy named-entity recognition (runs locally).

NER tags every PERSON mention; recurring names are almost always characters.
We merge "Elizabeth Bennet" and "Elizabeth" into one entry and keep names that
appear often enough, which filters out one-off mentions like authors in the front matter.
"""
from __future__ import annotations

import re
from collections import Counter

_nlp = None

MIN_MENTIONS = 5
MAX_CHARACTERS = 25
_TITLES = re.compile(r"^(mr|mrs|ms|miss|dr|sir|lady|lord|captain|professor)\.?\s+", re.I)


def _get_nlp():
    global _nlp
    if _nlp is None:
        import spacy

        from ..config import settings

        # Only the NER component is needed: disable the rest for ~3x speed.
        _nlp = spacy.load(settings.spacy_model, disable=["parser", "lemmatizer", "tagger", "attribute_ruler"])
        _nlp.max_length = 2_000_000
    return _nlp


def clean(name: str) -> str:
    name = re.sub(r"[’']s$", "", name.strip())
    name = re.sub(r"\s+", " ", name)
    return name.strip(" .,;:!?\"“”")


def sample_text(text: str, max_words: int, pieces: int = 4) -> str:
    """Take `pieces` evenly spaced windows instead of the whole book.

    Main characters recur all through a story, so ~40k words from four spots finds the
    same names as 120k words, at a third of the CPU time.
    """
    words = text.split()
    if len(words) <= max_words:
        return text
    size = max_words // pieces
    step = (len(words) - size) // (pieces - 1)
    return "\n".join(" ".join(words[i * step:i * step + size]) for i in range(pieces))


def extract_characters(text: str) -> list[tuple[str, int]]:
    if not text:
        return []
    from ..config import settings

    text = sample_text(text, settings.ner_max_words)
    nlp = _get_nlp()
    counts: Counter[str] = Counter()
    # Process in slices: keeps memory flat on long books.
    for i in range(0, len(text), 50_000):
        for ent in nlp(text[i:i + 50_000]).ents:
            if ent.label_ == "PERSON":
                name = clean(ent.text)
                if 2 <= len(name) <= 40 and name[0].isupper():
                    counts[name] += 1
    return merge_names(counts)


def merge_names(counts: Counter[str]) -> list[tuple[str, int]]:
    """Fold short forms into the most frequent full name that contains them.

    {"Elizabeth Bennet": 40, "Elizabeth": 300, "Mr. Darcy": 200, "Darcy": 150}
    -> [("Elizabeth Bennet", 340), ("Mr. Darcy", 350)]
    """
    merged: Counter[str] = Counter()
    full_names = sorted((n for n in counts if " " in n), key=lambda n: -counts[n])
    for name, n in counts.items():
        target = name
        if " " not in name:
            for full in full_names:
                if name in _TITLES.sub("", full).split():
                    target = full
                    break
        merged[target] += n
    return [(name, n) for name, n in merged.most_common(MAX_CHARACTERS) if n >= MIN_MENTIONS]
