"""Check a reply's quotations and saved-source numbers against the excerpts sent with the question.

This is a mechanical check, not a judgment of accuracy. It flags:
  - quoted passages that do not appear in the supplied excerpts, and
  - "saved source #N" references that were not among the supplied excerpts.
A single quoted word is not checked: it is mostly emphasis. A paraphrase cannot be checked this way, and a found quote can still be misused.
"""

import re

from .search import fold


EVIDENCE_MARKER = "\n\n[Supplied evidence]\n"
_QUOTE = re.compile(r"(?:(?<!\d)\"|[“”])((?:[^\"“”\n]|\n(?!\s*\n))*)[\"“”]")      # 5" is a size, not a start; may wrap onto the next line, not past a blank one
_SOURCE_REF = re.compile(r"\b(?:saved\s+)?source\s*#\s*(\d+)\b", re.IGNORECASE)
_ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…|\[\s*\.\.\.\s*\])\s*")


def split_user_message(content: str, evidence: str | None = None) -> tuple[str, str]:
    """A saved user message is the prompt, then the evidence after a fixed marker.

    Since 0.1.7 the evidence is also saved on its own, so a marker line inside it cannot mislead
    the split. Messages saved earlier (evidence None) are split at the last marker."""
    if evidence is not None and content.endswith(EVIDENCE_MARKER + evidence):
        return content[:len(content) - len(EVIDENCE_MARKER) - len(evidence)], evidence
    prompt, marker, evidence = content.rpartition(EVIDENCE_MARKER)
    if not marker:
        return content, ""
    return prompt, evidence


def normalize(text: str) -> str:
    text = fold(text)
    text = re.sub(r"[‘’`´]", "'", text)
    text = re.sub(r"[‐-―−]", "-", text)
    text = re.sub(r"[^\w'\- ]+", " ", text)
    return " ".join(text.split())


def quote_found(quote: str, evidence_normal: str) -> bool:
    """True when every part of the quote (split at ellipses) appears in the evidence, in order, as whole words.

    Both sides are normalized to single-space-separated words, so padding each with a space keeps a part from
    matching inside a longer word: "safe to swim" must not count as found in "unsafe to swim"."""
    position = 0
    parts = [normalize(part) for part in _ELLIPSIS.split(quote)]
    parts = [part for part in parts if part]
    if not parts:
        return True
    padded = f" {evidence_normal} "
    for part in parts:
        found = padded.find(f" {part} ", position)
        if found < 0:
            return False
        position = found + len(part) + 1      # just past the part; its trailing space can start the next one
    return True


def check(answer: str, evidence: str) -> dict:
    """Returns {"status": "none" | "ok" | "warning" | "unchecked", "quotes": [...], "sources": [...], "summary": str}."""
    # A mark that is never closed would swallow the start of the next quotation, so whole lines are also read by themselves.
    lines = answer.split("\n")
    marks = [sum(line.count(mark) for mark in '"“”') for line in lines]
    whole = [line for line, count in zip(lines, marks) if count % 2 == 0] if any(count % 2 for count in marks) else []
    quotes = [match.group(1).strip() for text in [answer, *whole] for match in _QUOTE.finditer(text)]
    # With nothing to check against, only longer quotations are worth a note.
    shortest = (1, 2) if evidence.strip() else (12, 3)
    quotes = [quote for quote in dict.fromkeys(quotes) if len(quote) >= shortest[0] and len(quote.split()) >= shortest[1]]
    cited = list(dict.fromkeys(int(number) for number in _SOURCE_REF.findall(answer)))
    if not quotes and not cited:
        return {"status": "none", "quotes": [], "sources": [], "summary": ""}
    if not evidence.strip():
        return {"status": "unchecked", "quotes": [{"text": quote, "found": None} for quote in quotes],
                "sources": [{"id": number, "found": None} for number in cited],
                "summary": "This reply quotes or cites sources, but no excerpt was sent with the question, "
                           "so nothing could be checked."}
    evidence_normal = normalize(evidence)
    supplied = {int(number) for number in _SOURCE_REF.findall(evidence)}
    quote_results = [{"text": quote, "found": quote_found(quote, evidence_normal)} for quote in quotes]
    source_results = [{"id": number, "found": number in supplied} for number in cited]
    missing_quotes = sum(1 for item in quote_results if not item["found"])
    missing_sources = [item["id"] for item in source_results if not item["found"]]
    parts = []
    if quote_results:
        parts.append(f"{len(quote_results) - missing_quotes} of {len(quote_results)} quotation"
                     f"{'s' if len(quote_results) != 1 else ''} found in the supplied excerpts")
    if missing_sources:
        parts.append("cites saved source " + ", ".join(f"#{number}" for number in missing_sources)
                     + ", which was not supplied")
    elif source_results:
        parts.append("every saved-source number it cites was supplied")
    status = "warning" if missing_quotes or missing_sources else "ok"
    return {"status": status, "quotes": quote_results, "sources": source_results,
            "summary": "Citation check: " + "; ".join(parts) + "."}
