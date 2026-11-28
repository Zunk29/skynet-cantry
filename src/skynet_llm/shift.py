"""Group validated visit events without counting repeated objections as extra visits."""

from collections import Counter, defaultdict


def group_topics(events):
    """Expose one section per topic with indices into original evidence-bearing events."""
    groups = defaultdict(list)
    for event_index, event in enumerate(events):
        groups[event["topic"]].append(event_index)
    return [
        {"topic": topic, "event_indices": indices} for topic, indices in groups.items()
    ]


def summarize(cards):
    topics = defaultdict(set)
    decision_relations = Counter()
    reviewed = 0
    pending_review = 0
    pending_crm = 0
    for visit_id, card in cards.items():
        pending_crm += card["status"] == "awaiting_crm_verification"
        if card["status"] == "needs_review":
            pending_review += 1
            continue
        review = card["review"]
        if review is None:
            continue
        reviewed += 1
        for group in group_topics(review["barriers"]):
            topics[group["topic"]].add(visit_id)
        decision_relations[review["decision_reason"]["relation"]] += 1

    return {
        "total_visits": len(cards),
        "reviewed_without_application": reviewed,
        "needs_review": pending_review,
        "pending_crm_verification": pending_crm,
        "objection_topics": {
            topic: {"visit_count": len(visits), "visit_ids": sorted(visits)}
            for topic, visits in sorted(topics.items())
        },
        "decision_reason_relations": dict(sorted(decision_relations.items())),
    }
