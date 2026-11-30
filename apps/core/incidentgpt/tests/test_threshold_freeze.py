"""The frozen abstention threshold (Task 19) cannot change by accident.

docs/experiments/threshold-freeze.md records the decision: the abstention threshold and the rules version it applies
to. Held-out trials and replays are scored against that pair, so changing either one afterwards would change what a
reported number means. This test pins the two values in code and requires the decision record to state the same
two, so editing the code without editing the record (or the record without the code) fails here.

To change the threshold on purpose: edit this test, the decision record and the sponsor's approval together, in one
reviewed change, and say in the record why. Nothing about a held-out result may be reported across such a change.
"""
from __future__ import annotations

import pathlib
import re

from incidentgpt.correlation import engine

FROZEN_THRESHOLD = 0.35
FROZEN_RULES_VERSION = "1.2"
RECORD = pathlib.Path(__file__).resolve().parents[4] / "docs" / "experiments" / "threshold-freeze.md"


def _record_value(label: str) -> str | None:
    """The value in the decision record's table row for `label`, or None while it is blank."""
    match = re.search(rf"^\|\s*{re.escape(label)}\s*\|\s*([^|\n]*?)\s*\|\s*$", RECORD.read_text(encoding="utf-8"), re.M)
    return (match.group(1) or None) if match else None


def test_the_abstention_threshold_is_the_frozen_value():
    assert engine.ABSTAIN_THRESHOLD == FROZEN_THRESHOLD


def test_the_rules_version_is_the_frozen_value():
    assert engine.CORRELATION_VERSION == FROZEN_RULES_VERSION


def test_the_decision_record_states_the_frozen_threshold():
    assert _record_value("Frozen threshold") == str(FROZEN_THRESHOLD)


def test_the_decision_record_states_the_rules_version_it_applies_to():
    assert _record_value("Rules version it applies to") == FROZEN_RULES_VERSION


def test_the_decision_record_says_who_approved_it_and_on_what_basis():
    # Not the sponsor's name or date (those are for the owner to add): that the row is not left blank, and that it
    # says the approval was reported, so nobody reads it as a signature.
    approval = _record_value("Approved by (sponsor) and date")
    assert approval and "reported" in approval.lower()
