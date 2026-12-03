from collections import Counter
from pathlib import Path

from backend.app.ingest.characters import merge_names
from backend.app.ingest.genres import from_subjects


def test_merge_short_names_into_full_names():
    counts = Counter({"Elizabeth Bennet": 40, "Elizabeth": 300, "Mr. Darcy": 200, "Darcy": 150, "Kitty": 3})
    merged = dict(merge_names(counts))
    assert merged == {"Elizabeth Bennet": 340, "Mr. Darcy": 350}  # Kitty dropped: too few mentions


def test_genre_rules():
    assert from_subjects(["Love stories", "Fiction"]) == "Romance"
    assert from_subjects(["Habit", "Self-help techniques"]) == "Self-help"
    assert from_subjects(["Fiction, general"]) == "Literary Fiction"
    assert from_subjects([]) is None


def test_filename_guess():
    from backend.app.ingest.enrich import guess_from_filename

    assert guess_from_filename(Path("Jane Austen - Pride and Prejudice (1813).epub")) == ("Pride and Prejudice", "Jane Austen")
    assert guess_from_filename(Path("Rebecca by Daphne du Maurier.pdf")) == ("Rebecca", "Daphne du Maurier")


def test_chunking_samples_evenly():
    from backend.app.ingest.pipeline import build_chunks

    text = " ".join(f"w{i}" for i in range(100_000))
    chunks = build_chunks("Title", "Author", "A description.", text)
    assert chunks[0] == ("summary", "Title by Author. A description.")
    assert len(chunks) == 31 and all(k == "text" for k, _ in chunks[1:])


def test_ner_text_is_sampled_from_four_spots():
    from backend.app.ingest.characters import sample_text

    text = " ".join(f"w{i}" for i in range(100_000))
    sampled = sample_text(text, 40_000).split()
    assert len(sampled) == 40_000
    assert sampled[0] == "w0" and sampled[-1] == "w99999"   # covers start and end of the book
    assert sample_text("short book", 40_000) == "short book"


def test_study_and_tech_books_go_to_education():
    from backend.app.ingest.genres import from_title

    for title in ["MCP", "Data Science", "SQL part-1", "RAG+Vector DB", "C++ For Dummies", "Cambridge IELTS 13"]:
        assert from_title(title) == "Education", title
    assert from_title("Rouge: A Dark Billionaire Romance") == "Romance"
    assert from_title("The 3 Mistakes of My Life") is None


def test_nonfiction_subject_is_not_fiction():
    assert from_subjects(["Computer Technology", "Nonfiction", "Computer hackers"]) == "Education"
    assert from_subjects(["Indic fiction (English)", "Cricket stories", "Business"]) == "Literary Fiction"


def test_junk_authors_are_dropped_and_names_tidied():
    from backend.app.ingest.metadata import clean_author

    for junk in ["Dale Seymour PUBLICATIONS", "GoalKicker.com", "Copier User", "user", "Cambridge University Press"]:
        assert clean_author(junk) is None, junk
    assert clean_author("Patterson, James") == "James Patterson"
    assert clean_author("chetan bhagat") == "Chetan Bhagat"
    assert clean_author("A. J. Finn") == "A. J. Finn"
    assert clean_author("Beaver, Kevin.; Davis, Peter T.") == "Kevin Beaver and Peter T. Davis"


def test_short_titles_dont_trust_random_online_matches():
    from backend.app.ingest.enrich import is_confident_match

    stranger = {"title": "MCP", "author_name": ["Dale Seymour Publications"]}
    assert not is_confident_match("MCP", None, stranger)
    assert is_confident_match("Becoming", "Michelle Obama", {"title": "Becoming", "author_name": ["Michelle Obama"]})
    assert not is_confident_match("Data Science", None, {"title": "Data Science", "author_name": ["Foster Provost"]})
