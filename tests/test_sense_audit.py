"""Tests for sense_audit.py — sense alignment audit logic."""
import pytest

from anki_george_german.sense_audit import (
    merge_notes_with_senses,
    build_words_block,
    analyse_results,
    AuditResult,
    SentenceResult,
)


def _make_note(word, translation, sentences_en, note_id=1):
    """Build a note dict matching the shape load_deck_notes() returns."""
    return {
        "note_id": note_id,
        "word": word,
        "translation": translation,
        "sentences": [
            {"sentence": f"German {i}", "sentence_translation": en}
            for i, en in enumerate(sentences_en, 1)
        ],
        "tags": [],
    }


SENSES_ETWA = [
    {"idx": 1, "labels": [], "gloss": "approximately"},
    {"idx": 2, "labels": [], "gloss": "for instance"},
    {"idx": 3, "labels": [], "gloss": "by any chance, possibly"},
]

SENSES_SCHLAG = [
    {"idx": 1, "labels": ["also", "figurative"], "gloss": "blow, hit"},
    {"idx": 2, "labels": ["music"], "gloss": "beat"},
    {"idx": 3, "labels": ["Austria", "informal"], "gloss": "whipped cream"},
]


# ═══════════════════════════════════════════════════════════════════════════
# merge_notes_with_senses
# ═══════════════════════════════════════════════════════════════════════════


class TestMergeNotesWithSenses:

    def test_attaches_senses(self):
        notes = [_make_note("etwa", "about, approximately", ["about ten"])]
        word_data = {"etwa": {"senses": SENSES_ETWA}}

        merged, stats = merge_notes_with_senses(notes, word_data)

        assert len(merged) == 1
        assert merged[0]["senses"] == SENSES_ETWA
        assert stats["with_senses"] == 1

    def test_excludes_missing_words(self):
        notes = [_make_note("unbekannt", "unknown", ["something"])]
        word_data = {"etwa": {"senses": SENSES_ETWA}}

        merged, stats = merge_notes_with_senses(notes, word_data)

        assert len(merged) == 0
        assert stats["not_in_worddata"] == 1

    def test_excludes_words_without_senses(self):
        notes = [_make_note("etwa", "about", ["about ten"])]
        word_data = {"etwa": {"pos": "adverb"}}

        merged, stats = merge_notes_with_senses(notes, word_data)

        assert len(merged) == 0
        assert stats["no_senses"] == 1

    def test_mixed_coverage(self):
        notes = [
            _make_note("etwa", "about", ["about ten"], note_id=1),
            _make_note("unbekannt", "unknown", ["something"], note_id=2),
            _make_note("der Schlag", "blow", ["a blow"], note_id=3),
        ]
        word_data = {
            "etwa": {"senses": SENSES_ETWA},
            "der Schlag": {"senses": SENSES_SCHLAG},
        }

        merged, stats = merge_notes_with_senses(notes, word_data)

        assert len(merged) == 2
        assert stats["with_senses"] == 2
        assert stats["not_in_worddata"] == 1


# ═══════════════════════════════════════════════════════════════════════════
# build_words_block
# ═══════════════════════════════════════════════════════════════════════════


class TestBuildWordsBlock:

    def test_includes_all_fields(self):
        note = _make_note("etwa", "about, approximately",
                          ["about ten", "for instance"])
        note["senses"] = SENSES_ETWA

        block = build_words_block([note])

        assert "etwa" in block
        assert "about, approximately" in block
        assert "approximately" in block
        assert "for instance" in block
        assert "by any chance" in block
        assert "about ten" in block

    def test_multiple_notes(self):
        n1 = _make_note("etwa", "about", ["about ten"])
        n1["senses"] = SENSES_ETWA
        n2 = _make_note("der Schlag", "blow", ["a blow"])
        n2["senses"] = SENSES_SCHLAG

        block = build_words_block([n1, n2])

        assert "1. Word: etwa" in block
        assert "2. Word: der Schlag" in block


# ═══════════════════════════════════════════════════════════════════════════
# analyse_results
# ═══════════════════════════════════════════════════════════════════════════


class TestAnalyseResults:

    def test_all_aligned(self):
        notes = [_make_note("etwa", "about, approximately",
                            ["about ten", "roughly five"])]
        notes[0]["senses"] = SENSES_ETWA

        llm_results = [{
            "word": "etwa",
            "sentences": [
                {"sentence_idx": 1, "sense_idx": 1,
                 "aligns_with_translation": True,
                 "confidence": "high", "reason": "approximation"},
                {"sentence_idx": 2, "sense_idx": 1,
                 "aligns_with_translation": True,
                 "confidence": "high", "reason": "approximation"},
            ],
        }]

        results = analyse_results(notes, llm_results)

        assert len(results) == 1
        assert results[0].recommendation == "ok"
        assert not results[0].has_mismatch

    def test_high_confidence_mismatch(self):
        notes = [_make_note("etwa", "about, approximately",
                            ["about ten", "perhaps you forgot"])]
        notes[0]["senses"] = SENSES_ETWA

        llm_results = [{
            "word": "etwa",
            "sentences": [
                {"sentence_idx": 1, "sense_idx": 1,
                 "aligns_with_translation": True,
                 "confidence": "high", "reason": "approximation"},
                {"sentence_idx": 2, "sense_idx": 3,
                 "aligns_with_translation": False,
                 "confidence": "high", "reason": "rhetorical particle"},
            ],
        }]

        results = analyse_results(notes, llm_results)

        assert results[0].recommendation == "split"
        assert results[0].has_mismatch
        assert len(results[0].mismatched_senses) == 1
        assert results[0].mismatched_senses[0]["sense_idx"] == 3

    def test_low_confidence_mismatch(self):
        notes = [_make_note("etwa", "about, approximately",
                            ["about ten", "maybe five"])]
        notes[0]["senses"] = SENSES_ETWA

        llm_results = [{
            "word": "etwa",
            "sentences": [
                {"sentence_idx": 1, "sense_idx": 1,
                 "aligns_with_translation": True,
                 "confidence": "high", "reason": "approximation"},
                {"sentence_idx": 2, "sense_idx": 2,
                 "aligns_with_translation": False,
                 "confidence": "low", "reason": "unclear"},
            ],
        }]

        results = analyse_results(notes, llm_results)

        assert results[0].recommendation == "review"

    def test_missing_word_in_llm_results(self):
        notes = [_make_note("etwa", "about", ["about ten"])]
        notes[0]["senses"] = SENSES_ETWA

        llm_results = []

        results = analyse_results(notes, llm_results)

        assert len(results) == 1
        assert results[0].recommendation == "ok"
        assert len(results[0].sentence_results) == 0
