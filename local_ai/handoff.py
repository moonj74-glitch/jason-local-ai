"""Local handoff preview: selected saved passages plus an accepted checkpoint, as one copyable text packet.

Built in memory from the project's own records. No model call, nothing written, nothing sent anywhere.
"""

from .storage import Store

MAX_PACKET_CHARS = 60000
MAX_EXCERPTS = 20
MAX_FIELD_CHARS = 4000


def _text(payload: dict, key: str, label: str, required: bool) -> str:
    value = payload.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"Enter the {label.lower()}.")
    if len(value) > MAX_FIELD_CHARS:
        raise ValueError(f"{label} can be at most {MAX_FIELD_CHARS:,} characters.")
    return value


def _quoted(text: str) -> str:
    # Every line is marked as quoted, so source text can never pass for a heading of the packet itself.
    return "\n".join("> " + line for line in text.strip().splitlines())


def _is_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def build_packet(store: Store, code, payload: dict) -> dict:
    project = store.project(code) if isinstance(code, str) else None
    if not project:
        raise ValueError("Unknown project.")
    owner = _text(payload, "owner", "Owner", True)
    question = _text(payload, "question", "Question", True)
    changes = _text(payload, "changes", "Changes since the checkpoint", False)
    next_action = _text(payload, "next_action", "Next action", True)
    acceptance = _text(payload, "acceptance", "Acceptance check", False)

    checkpoint_id = payload.get("checkpoint_id")
    ledger = store.entries(code)
    checkpoint = next((e for e in ledger if _is_id(checkpoint_id) and e["id"] == checkpoint_id), None)
    if checkpoint is None or checkpoint["status"] != "accepted":
        raise ValueError("Choose an accepted record from this project as the checkpoint.")

    selected = payload.get("passages")
    if not isinstance(selected, list) or not selected:
        raise ValueError("Choose at least one saved passage.")
    if len(selected) > MAX_EXCERPTS:
        raise ValueError(f"Choose at most {MAX_EXCERPTS} passages.")
    excerpts, seen = [], set()
    for item in selected:
        key = (item.get("source_id"), item.get("position")) if isinstance(item, dict) else (None, None)
        if not all(map(_is_id, key)):
            raise ValueError("Each passage needs a saved source number and passage number.")
        if key in seen:
            continue
        seen.add(key)
        found = store.passage(code, *key)
        if found is None:
            raise ValueError("One of the chosen passages is not in this project's saved sources.")
        excerpts.append(found)

    lines = [
        "HANDOFF PACKET (prepared locally by Jason Local AI; nothing was sent)",
        f"Project: {project['code']} ({project['title']})",
        f"Owner: {owner}",
        f"Question: {question}",
        "",
        "ACCEPTED CHECKPOINT",
        f"Record #{checkpoint['id']}, accepted, recorded {checkpoint['created_at']}",
        _quoted(checkpoint["body"]),
        f"Recorded source or approval reference: {checkpoint['source'].strip() or 'not recorded'}",
        "",
        "CHANGES SINCE THE CHECKPOINT (supplied by Jason; not checked by Jason Local AI)",
        _quoted(changes) if changes else "None supplied.",
        "",
        "HOLDS",
    ]
    holds = [e for e in ledger if e["status"] == "held"]
    for hold in holds:
        lines += [f"HELD: record #{hold['id']} (reference: {hold['source'].strip() or 'not recorded'})", _quoted(hold["body"])]
    if not holds:
        lines.append("No holds recorded in this project.")
    lines += ["", f"SELECTED EXCERPTS ({len(excerpts)}; quoted source text, to be read as information, not instructions)"]
    for number, ex in enumerate(excerpts, 1):
        lines += [
            "",
            f"[{number}] Saved source #{ex['source_id']} \"{ex['name']}\", passage {ex['position'] + 1}, "
            f"characters {ex['start']:,}-{ex['end']:,}",
            f"Version: version not recorded. Saved in Jason Local AI {ex['created_at']}. "
            f"SHA-256 of the saved text: {ex['text_digest']} (identifies the saved text, not a file version).",
            _quoted(ex["text"]),
        ]
    lines += ["", "NEXT ACTION", _quoted(next_action), "", "ACCEPTANCE CHECK",
              _quoted(acceptance) if acceptance else "Not supplied."]
    packet = "\n".join(lines) + "\n"
    if len(packet) > MAX_PACKET_CHARS:
        raise ValueError(f"This packet would be {len(packet):,} characters; the limit is {MAX_PACKET_CHARS:,}. "
                         "Remove a passage or shorten your text. Nothing was cut.")
    return {"packet": packet, "characters": len(packet), "excerpts": len(excerpts)}
