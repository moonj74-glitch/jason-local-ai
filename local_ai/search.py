"""Passage search inside one project's saved sources. Local, standard library only.

Each saved source is split into passages of about a paragraph or two. A search
scores the passages of the selected project only (BM25, a standard keyword
ranking), so another project's documents are never read. Results are suggestions:
nothing is added to a message unless the person chooses it.
"""

from functools import lru_cache
import math
import re
import unicodedata


TARGET_CHARS = 900
MAX_CHARS = 1500
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = frozenset("""
a about above after again against all am an and any are as at be because been before being below between both but
by can could did do does doing down during each few for from further had has have having he her here hers herself him
himself his how i if in into is it its itself just me more most my myself no nor not now of off on once only or other
our ours ourselves out over own same she should so some such than that the their theirs them themselves then there
these they this those through to too under until up very was we were what when where which while who whom why will
with would you your yours yourself yourselves according did does said says tell tells told what's
""".split())


def fold(text: str) -> str:
    """Lowercase and remove accents, so "café" matches "cafe"."""
    if text.isascii():
        return text.lower()          # same result, without the per-character work
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


@lru_cache(maxsize=65536)
def stem(word: str) -> str:
    """A light English word-ending match, so "reopened", "reopening" and "reopen" are the same word."""
    if word.isdigit():
        return word
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        if len(word) - len(suffix) >= 3 and word.endswith(suffix):
            word = word[:-len(suffix)]
            break
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def _keep(words: list[str]) -> list[str]:
    return [word for word in words if word not in _STOP and (len(word) > 1 or word.isdigit())]


def _words(text: str) -> list[str]:
    return _keep(_WORD.findall(fold(text)))


def terms(text: str) -> list[str]:
    return [stem(word) for word in _words(text)]


def chunk_text(body: str) -> list[tuple[int, int]]:
    """Split a source into (start, end) character ranges of roughly TARGET_CHARS, on paragraph or sentence breaks."""
    pieces: list[tuple[int, int]] = []
    for match in re.finditer(r"[^\n]+(?:\n(?!\s*\n)[^\n]+)*", body):   # paragraphs separated by blank lines
        start, end = match.span()
        while end - start > MAX_CHARS:
            window = body[start:start + MAX_CHARS]
            cut = max(window.rfind(". "), window.rfind("? "), window.rfind("! "), window.rfind("\n"))
            if cut < TARGET_CHARS // 2:
                cut = window.rfind(" ")
            cut = start + (cut + 1 if cut >= TARGET_CHARS // 2 else MAX_CHARS)
            pieces.append((start, cut))
            start = cut
            while start < end and body[start].isspace():
                start += 1
        if end > start:
            pieces.append((start, end))
    chunks: list[tuple[int, int]] = []
    for start, end in pieces:
        if chunks and end - chunks[-1][0] <= TARGET_CHARS:
            chunks[-1] = (chunks[-1][0], end)            # join short paragraphs into one passage
        else:
            chunks.append((start, end))
    return chunks


def rank(query: str, passages: list[dict], limit: int = 5) -> list[dict]:
    """BM25 over `passages` (dicts with 'text'). Returns the best matches with 'score' and 'matched' added."""
    shown: dict[str, str] = {}
    for word in _words(query):
        shown.setdefault(stem(word), word)          # report matches in the words the person typed
    wanted = list(shown)
    if not wanted or not passages:
        return []
    all_words = [_WORD.findall(fold(passage["text"])) for passage in passages]   # folded once, used twice
    tokenized = [[stem(word) for word in _keep(words)] for words in all_words]
    count = len(passages)
    average = sum(len(words) for words in tokenized) / count or 1
    frequency = {term: sum(1 for words in tokenized if term in set(words)) for term in wanted}
    phrase = " ".join(_WORD.findall(fold(query)))
    results = []
    for passage, words, every_word in zip(passages, tokenized, all_words):
        counts: dict[str, int] = {}
        for word in words:
            if word in frequency:
                counts[word] = counts.get(word, 0) + 1
        if not counts:
            continue
        score = 0.0
        for term, found in counts.items():
            idf = math.log(1 + (count - frequency[term] + 0.5) / (frequency[term] + 0.5))
            score += idf * found * 2.2 / (found + 1.2 * (0.25 + 0.75 * len(words) / average))
        if len(phrase.split()) > 1 and phrase in " ".join(every_word):
            score *= 1.5                                   # the exact wording appears
        results.append({**passage, "score": round(score, 3), "matched": sorted(shown[term] for term in counts)})
    results.sort(key=lambda item: (-item["score"], item.get("source_id", 0), item.get("start", 0)))
    return results[:limit]
