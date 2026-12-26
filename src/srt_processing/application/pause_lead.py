"""Batch only unseen pause candidates and bind decisions to their immutable inputs."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json

from srt_processing.domain.pause_lead import candidate, guard_decision
from .ports import PauseLeadPreprocessor, SubtitleArtifactStore


BATCH_SIZE = 24
MAX_BATCHES = 3


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _validate(item):
    if (not isinstance(item, dict) or set(item) != {"id", "action", "prefix_word_count", "reason"}
            or not isinstance(item["id"], str) or not isinstance(item["reason"], str)
            or item["action"] not in ("keep", "trim_start", "omit_prefix", "omit_sentence")
            or type(item["prefix_word_count"]) is not int or not 0 <= item["prefix_word_count"] <= 2):
        raise ValueError("invalid pause decision")
    return item


def _call(provider, batch):
    try:
        data = json.loads(provider.decide(batch))
        if not isinstance(data, dict) or set(data) != {"decisions"} or not isinstance(data["decisions"], list):
            raise ValueError("invalid decision envelope")
        items = [_validate(item) for item in data["decisions"]]
        by_id = {item["id"]: item for item in items}
        if len(items) != len(batch) or set(by_id) != {row["id"] for row in batch}:
            raise ValueError("invalid decision IDs")
        return by_id, None
    except (ValueError, TypeError):
        return {}, "pause_lead.schema"
    except (RuntimeError, OSError):
        return {}, "pause_lead.provider"


def preprocess(alignment, analyses, provider: PauseLeadPreprocessor, store: SubtitleArtifactStore, workspace):
    sentences = alignment.sentences
    candidates = []
    keys = {}
    decisions = {}
    pending = {}
    for i, sentence in enumerate(sentences):
        words = alignment.words[int(sentence.first_word_id[1:]) - 1:int(sentence.last_word_id[1:])]
        row = candidate(sentence.id, words, analyses.get(sentence.id),
                        sentences[i - 1].text if i else None,
                        sentences[i + 1].text if i + 1 < len(sentences) else None)
        if row is None:
            continue
        candidates.append(row)
        # Include read-only context since a transition can be meaningful in one context only.
        key = _digest([dict(provider.identity), [w.text for w in words],
                       [b.start_ms - a.end_ms for a, b in zip(words, words[1:])],
                       _digest(row["syntax_hints"]), row["prev_sentence"], row["next_sentence"]])
        keys[sentence.id] = key
        path = str(workspace / "pause_lead_cache" / f"{key}.json")
        if store.exists(path):
            cached = json.loads(store.read_bytes(path))
            if cached["cache_key"] != key or cached["checksum"] != _digest(cached["decision"]):
                raise ValueError("pause decision cache evidence conflict")
            decisions[key] = (_validate(cached["decision"]), None)
        else:
            pending.setdefault(key, row)

    rows = tuple(pending.values())
    batches = [rows[i:i + BATCH_SIZE] for i in range(0, len(rows), BATCH_SIZE)]
    with ThreadPoolExecutor(max_workers=MAX_BATCHES) as pool:
        results = pool.map(lambda batch: _call(provider, batch), batches)
        for batch, (by_id, warning) in zip(batches, results):
            for row in batch:
                key = keys[row["id"]]
                decision = by_id.get(row["id"])
                decisions[key] = decision, warning
                if decision is not None:
                    path = str(workspace / "pause_lead_cache" / f"{key}.json")
                    data = json.dumps({"cache_key": key, "decision": decision, "checksum": _digest(decision)}).encode()
                    store.publish(store.stage_bytes(path, data), path, overwrite=False)
    records = []
    for row in candidates:
        key = keys[row["id"]]
        decision, warning = decisions[key]
        if decision is None:
            action = {"action": "keep", "prefix_word_count": 0, "reason": "fallback", "warning": warning}
        else:
            action = guard_decision(row, decision)
        records.append({**action, "id": row["id"], "cache_key": key})
    return tuple(records), len(batches), len(candidates) - len(rows)
