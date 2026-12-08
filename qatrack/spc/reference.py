"""MPPG 8.b guideline reference values — loader (task 1.9, design D6).

The YAML file is centre-editable policy data: fnmatch on metric family (or
test name) maps a test to reference tolerance/action values plus a citation.
Entries are evaluated in order and the LAST match wins, so appending a more
specific entry below a generic one overrides it.
"""

import fnmatch
import functools
from pathlib import Path

import yaml

MPPG8B_YAML = Path(__file__).with_name("mppg8b_reference.yaml")


@functools.lru_cache(maxsize=1)
def load_reference(path=None):
    """Parse ``mppg8b_reference.yaml`` (cached per process)."""
    from pathlib import Path as _Path

    resolved = _Path(path) if path else MPPG8B_YAML
    raw = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    return {
        "citation": raw.get("citation", ""),
        "families": [
            {k: v for k, v in entry.items() if v is not None}
            for entry in (raw.get("families") or [])
        ],
    }


def reference_for(metric_family, test_name=""):
    """The guideline entry for a test, or None when no family maps to it.

    Last match wins (override precedence). Matching is fnmatch against the
    metric family first — the same convention the dashboard tiers use —
    falling back to the raw test name for unregistered families.
    """
    family = (metric_family or "").lower()
    name = (test_name or "").lower()
    hit = None
    for entry in load_reference()["families"]:
        pattern = entry.get("pattern", "").lower()
        if fnmatch.fnmatch(family, pattern) or fnmatch.fnmatch(name, pattern):
            hit = entry
    return hit
