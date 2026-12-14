"""Exercise both choices in the practice window with actual loopback agents."""

import pytest

from humanai_coordination.practice import DemoOwner


@pytest.mark.parametrize("decision", ["approve", "withdraw"])
def test_practice_preserves_owner_choice_across_live_sessions(tmp_path, decision):
    owner = DemoOwner(tmp_path)
    preview = owner.preview_need()
    assert preview["quantity"] == 24
    need = owner.sign_need(preview["preview_id"])
    review = owner.contact(need, "join", None)
    assert review["phase"] == "review" and not review["approved"]
    assert "72 units" in review["simulation"]
    assert review["terms"]["savings_minor"] == 144
    assert owner.sellers[0].report()["inventory"]["booked_units"] == 0
    result = owner.contact(
        need, decision, review["terms"]["proposal_id"] if decision == "approve" else None
    )
    assert result == owner.contact(need, "status", None)
    if decision == "approve":
        assert result["phase"] == "reserved" and "£4.32" in result["simulation"]
        assert owner.sellers[0].report()["inventory"]["available_units"] == 28
        assert owner.sellers[1].report()["closed_unbooked_units"] == 72
    else:
        assert result["phase"] == "withdrawn"
        for seller in owner.sellers:
            report = seller.report()
            assert report["inventory"]["booked_units"] == 0
            assert report["closed_unbooked_units"] == 48
