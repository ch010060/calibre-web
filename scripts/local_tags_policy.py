"""Offline scoring. Keep the calibrated vocabulary private and resolve current library IDs at run time."""
import re
import unicodedata
from collections import defaultdict


def _key(tag):
    prefix, separator, name = unicodedata.normalize("NFKC", tag).partition(":")
    if not separator:
        prefix, name = "", prefix
    name = re.sub(r"!\[[^]]*\]\([^)]*\)", "", name)
    return prefix, "".join(c for c in name.casefold() if c.isalnum())


def score(raw, policy, catalog, manual):
    """Return all qualifying concepts. Only accepted and pending rows can be staged."""
    pages = memoryview(raw)
    if (policy["version"] != 1 or pages.format != "f" or pages.ndim != 2 or
            not 1 <= len(pages) <= 32 or pages.shape[1] != policy["width"]):
        raise ValueError("Unexpected policy or score matrix")

    aliases = policy["aliases"]
    choices = defaultdict(list)
    for tag_id, name in catalog.items():
        prefix, label = _key(name)
        concept = aliases.get(prefix, {}).get(label)
        if prefix and concept:
            choices[concept].append((tag_id, name, prefix))
    known = {aliases.get(prefix, {}).get(label) for prefix, label in map(_key, manual)}

    accepted, pending, audit = [], [], []
    for concept, rule in policy["terms"].items():
        column, threshold, minimum = rule["column"], rule["threshold"], rule["minimum"]
        if not (0 <= column < pages.shape[1] and 0 < threshold <= 1 and 1 <= minimum <= 32):
            raise ValueError("Invalid calibration")
        values = [pages[i, column] for i in range(len(pages))]
        if any(not 0 <= value <= 1 for value in values):
            raise ValueError("Invalid model score")
        peak = max(values)
        support = sum(value >= 0.5 for value in values)
        fit = sum(value >= threshold for value in values) >= minimum
        if not fit and peak < 0.8 and support < 2:
            continue

        options = choices[concept]
        tag_id = tag_name = None
        if len(options) == 1:
            tag_id, tag_name, _ = options[0]
        elif options:
            votes = [rule["votes"].get(prefix, 0) for _, _, prefix in options]
            strongest = max(votes)
            if strongest >= 3 and strongest >= 0.8 * sum(votes):
                tag_id, tag_name, _ = options[votes.index(strongest)]

        row = dict(concept=concept, tag_id=tag_id, tag_name=tag_name, peak=peak, support=support,
                   panel=rule["panel"], fit=fit, primary=False)
        if concept in known or tag_id is None:
            row["state"] = "manual" if concept in known else "unresolved"
            audit.append(row)
        elif len(options) == 1 and fit and (peak >= 0.95 or (peak >= 0.8 and support >= 2)):
            row.update(state="accepted", primary=True)
            accepted.append(row)
        else:
            row["state"] = "pending"
            pending.append(row)

    accepted.sort(key=lambda r: (-r["peak"], r["concept"]))
    pending.sort(key=lambda r: (not r["panel"], not r["fit"], -r["peak"], -r["support"], r["concept"]))
    median = next((n for marker, n in policy["medians"] if marker in manual), 0)
    # Density affects presentation only. Even secondary suggestions stay in the result.
    limit = min(4, max(2, median - len(manual) - len(accepted)))
    for i, row in enumerate(pending):
        row["primary"] = row["panel"] or i < limit
    return accepted + pending + audit
