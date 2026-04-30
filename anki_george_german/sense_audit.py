#!/usr/bin/env python3
"""Audit sense alignment between WordTranslation and example sentences.

Cross-references vocab notes with Wiktionary sense inventories from
word_data.json, then uses the LLM to classify which sense each sentence
demonstrates. Flags mismatches where a sentence uses a different sense
than the card's WordTranslation.

Usage:
    anki-german enrich sense-audit [--dry-run] [--apply] [--batch-size 15] [--words w1 w2]
"""

import json
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

from . import DATA_DIR
from ._anki import anki, DECK, MODEL, fetch_vocab_notes

AUDIT_MODEL = "aws:anthropic.claude-sonnet-4-6"
BATCH_SIZE = 15

AUDIT_PROMPT = """\
You are classifying German vocabulary flashcard sentences against \
Wiktionary sense inventories.

For each word below, determine which Wiktionary sense each example \
sentence's English translation best matches.

Rules:
- Match each sentence_translation to the closest Wiktionary sense by meaning
- A sentence "aligns" with the card translation if it uses a sense that \
the WordTranslation covers (same meaning, even if phrased differently)
- A sentence "mismatches" if it uses a clearly different sense
- sense_idx 0 means no matching Wiktionary sense found
- When uncertain, set confidence to "low"

Return ONLY a JSON array (no markdown, no commentary). Each element:
{{
  "word": "<the word field exactly as given>",
  "sentences": [
    {{
      "sentence_idx": <1-based>,
      "sense_idx": <best matching Wiktionary sense idx, or 0>,
      "aligns_with_translation": true/false,
      "confidence": "high|medium|low",
      "reason": "<brief explanation>"
    }}
  ]
}}

Words:
{words_block}"""


def load_word_data():
    """Load word_data.json and return dict keyed by word."""
    path = DATA_DIR / "word_data.json"
    if not path.exists():
        print(f"ERROR: {path} not found. Run: anki-german enrich worddata",
              file=sys.stderr)
        sys.exit(1)
    with open(path) as f:
        return json.load(f)


def load_deck_notes():
    """Fetch all vocab notes and parse pipe-separated fields into per-sentence dicts."""
    raw_notes = fetch_vocab_notes()
    notes = []
    for note in raw_notes:
        fields = note["fields"]
        word = fields["Word"]["value"]
        translation = fields["WordTranslation"]["value"]
        sentence_raw = fields.get("Sentence", {}).get("value", "")
        trans_raw = fields.get("SentenceTranslation", {}).get("value", "")

        if not sentence_raw or not trans_raw:
            continue

        sentences_de = sentence_raw.split("|")
        sentences_en = trans_raw.split("|")

        sentence_pairs = []
        for i, (de, en) in enumerate(zip(sentences_de, sentences_en)):
            sentence_pairs.append({
                "sentence": de.strip(),
                "sentence_translation": en.strip(),
            })

        notes.append({
            "note_id": note["noteId"],
            "word": word,
            "translation": translation,
            "sentences": sentence_pairs,
            "tags": note.get("tags", []),
        })
    return notes


def merge_notes_with_senses(notes, word_data):
    """Attach Wiktionary sense inventories to notes that have them.

    Returns (merged_notes, coverage_stats).
    """
    merged = []
    missing = 0
    no_senses = 0

    for note in notes:
        entry = word_data.get(note["word"])
        if not entry:
            missing += 1
            continue
        senses = entry.get("senses")
        if not senses:
            no_senses += 1
            continue
        note["senses"] = senses
        merged.append(note)

    stats = {
        "total_notes": len(notes),
        "with_senses": len(merged),
        "not_in_worddata": missing,
        "no_senses": no_senses,
    }
    return merged, stats


def build_words_block(batch):
    """Format a batch of notes for the LLM prompt."""
    lines = []
    for i, note in enumerate(batch, 1):
        lines.append(f"{i}. Word: {note['word']}")
        lines.append(f"   Card translation: {note['translation']}")
        lines.append(f"   Wiktionary senses:")
        for s in note["senses"]:
            labels = f" [{', '.join(s['labels'])}]" if s.get("labels") else ""
            lines.append(f"     {s['idx']}. {s['gloss']}{labels}")
        lines.append(f"   Sentences:")
        for j, sp in enumerate(note["sentences"], 1):
            lines.append(f"     {j}. {sp['sentence_translation']}")
        lines.append("")
    return "\n".join(lines)


def classify_batch(batch, token):
    """Send a batch to the LLM and return sense classifications."""
    from ._llm import call_llm_with_retry

    words_block = build_words_block(batch)
    prompt = AUDIT_PROMPT.format(words_block=words_block)

    return call_llm_with_retry(
        [{"role": "user", "content": prompt}],
        token,
        model=AUDIT_MODEL,
        max_tokens=8192,
        expect_len=len(batch),
    )


@dataclass
class SentenceResult:
    sentence_idx: int
    sense_idx: int
    aligns: bool
    confidence: str
    reason: str


@dataclass
class AuditResult:
    note_id: int
    word: str
    translation: str
    num_senses: int
    sentence_results: list = field(default_factory=list)
    has_mismatch: bool = False
    mismatched_senses: list = field(default_factory=list)
    recommendation: str = "ok"


def analyse_results(notes, llm_results):
    """Merge LLM classifications with note data, compute recommendations."""
    result_map = {}
    for item in llm_results:
        result_map[item["word"]] = item["sentences"]

    results = []
    for note in notes:
        classifications = result_map.get(note["word"], [])
        ar = AuditResult(
            note_id=note["note_id"],
            word=note["word"],
            translation=note["translation"],
            num_senses=len(note["senses"]),
        )

        mismatched = []
        has_high_mismatch = False
        has_low_mismatch = False

        for cls in classifications:
            sr = SentenceResult(
                sentence_idx=cls["sentence_idx"],
                sense_idx=cls.get("sense_idx", 0),
                aligns=cls.get("aligns_with_translation", True),
                confidence=cls.get("confidence", "low"),
                reason=cls.get("reason", ""),
            )
            ar.sentence_results.append(sr)

            if not sr.aligns:
                sense_gloss = ""
                for s in note["senses"]:
                    if s["idx"] == sr.sense_idx:
                        sense_gloss = s["gloss"]
                        break
                mismatched.append({
                    "sentence_idx": sr.sentence_idx,
                    "sense_idx": sr.sense_idx,
                    "sense_gloss": sense_gloss,
                    "confidence": sr.confidence,
                })
                if sr.confidence == "high":
                    has_high_mismatch = True
                else:
                    has_low_mismatch = True

        ar.has_mismatch = bool(mismatched)
        ar.mismatched_senses = mismatched

        if has_high_mismatch:
            ar.recommendation = "split"
        elif has_low_mismatch:
            ar.recommendation = "review"
        else:
            ar.recommendation = "ok"

        results.append(ar)

    return results


def print_report(results, coverage_stats):
    """Print console summary."""
    total = coverage_stats["total_notes"]
    audited = coverage_stats["with_senses"]
    missing = coverage_stats["not_in_worddata"]
    no_senses = coverage_stats["no_senses"]

    print(f"\n── Sense Alignment Audit ──\n")
    print(f"  Deck notes:        {total}")
    print(f"  Audited:           {audited}")
    print(f"  Not in word_data:  {missing}")
    print(f"  No Wiktionary senses: {no_senses}")

    ok = sum(1 for r in results if r.recommendation == "ok")
    review = sum(1 for r in results if r.recommendation == "review")
    split = sum(1 for r in results if r.recommendation == "split")

    print(f"\n  Aligned:           {ok}")
    print(f"  Needs review:      {review}")
    print(f"  Split candidates:  {split}")

    if split:
        print(f"\n── Split Candidates (high-confidence mismatches) ──\n")
        for r in sorted(
            (r for r in results if r.recommendation == "split"),
            key=lambda r: r.word,
        ):
            print(f"  {r.word} ({r.translation})")
            for m in r.mismatched_senses:
                conf = f"[{m['confidence']}]" if m["confidence"] != "high" else ""
                print(f"    sent {m['sentence_idx']}: "
                      f"sense {m['sense_idx']} \"{m['sense_gloss']}\" {conf}")

    if review:
        print(f"\n── Needs Review (low/medium confidence) ──\n")
        for r in sorted(
            (r for r in results if r.recommendation == "review"),
            key=lambda r: r.word,
        ):
            print(f"  {r.word} ({r.translation})")
            for m in r.mismatched_senses:
                print(f"    sent {m['sentence_idx']}: "
                      f"sense {m['sense_idx']} \"{m['sense_gloss']}\" "
                      f"[{m['confidence']}]")


def write_json_report(results, path):
    """Write machine-readable audit results."""
    data = [asdict(r) for r in results]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"\n  JSON report written to {path}")


def apply_tags(results):
    """Tag notes in Anki with sense:: tags."""
    tag_map = {
        "ok": "sense::aligned",
        "review": "sense::review",
        "split": "sense::split-candidate",
    }

    # Clear existing sense:: tags first
    all_note_ids = [r.note_id for r in results]
    for tag in tag_map.values():
        anki("removeTags", notes=all_note_ids, tags=tag)

    # Apply new tags
    for tag_key, tag_value in tag_map.items():
        note_ids = [r.note_id for r in results if r.recommendation == tag_key]
        if note_ids:
            anki("addTags", notes=note_ids, tags=tag_value)
            print(f"  Tagged {len(note_ids)} notes with {tag_value}")


def run(args):
    """Execute sense audit."""
    dry_run = getattr(args, "dry_run", False)
    apply = getattr(args, "apply", False)
    batch_size = getattr(args, "batch_size", BATCH_SIZE)
    word_filter = getattr(args, "words", None)

    word_data = load_word_data()
    print(f"Loaded {len(word_data)} words from word_data.json")

    notes = load_deck_notes()
    print(f"Fetched {len(notes)} vocab notes from Anki")

    merged, coverage_stats = merge_notes_with_senses(notes, word_data)

    if word_filter:
        word_filter_lower = [w.lower() for w in word_filter]
        merged = [n for n in merged
                  if any(w in n["word"].lower() for w in word_filter_lower)]
        print(f"Filtered to {len(merged)} notes matching: {', '.join(word_filter)}")

    if not merged:
        print("No notes to audit.")
        return

    if dry_run:
        print(f"\n── Coverage Report (dry run) ──\n")
        print(f"  Total notes:       {coverage_stats['total_notes']}")
        print(f"  Have senses:       {coverage_stats['with_senses']}")
        print(f"  Not in word_data:  {coverage_stats['not_in_worddata']}")
        print(f"  No senses:         {coverage_stats['no_senses']}")
        print(f"\n  Would audit {len(merged)} notes in "
              f"{(len(merged) + batch_size - 1) // batch_size} LLM batches.")

        multi = [n for n in merged if len(n["senses"]) >= 3]
        print(f"  Notes with 3+ senses: {len(multi)}")
        five_plus = [n for n in merged if len(n["senses"]) >= 5]
        print(f"  Notes with 5+ senses: {len(five_plus)}")
        return

    from ._llm import get_floodgate_token

    print("\nAuthenticating...")
    token = get_floodgate_token()

    all_llm_results = []
    failed = 0

    for i in range(0, len(merged), batch_size):
        batch = merged[i:i + batch_size]
        batch_num = i // batch_size + 1
        total_batches = (len(merged) + batch_size - 1) // batch_size
        print(f"  Batch {batch_num}/{total_batches} "
              f"({len(batch)} notes: {batch[0]['word']} … {batch[-1]['word']})")

        result = classify_batch(batch, token)
        if result is None:
            print(f"    FAILED: LLM returned no result")
            failed += len(batch)
            continue

        all_llm_results.extend(result)

    if not all_llm_results:
        print("\nNo results from LLM. Aborting.")
        return

    results = analyse_results(merged, all_llm_results)
    print_report(results, coverage_stats)

    report_path = DATA_DIR / "generated" / "sense_audit.json"
    write_json_report(results, report_path)

    if apply:
        print(f"\n── Applying tags ──")
        apply_tags(results)

    if failed:
        print(f"\n  WARNING: {failed} notes failed LLM classification")

    print("\nDone.")
