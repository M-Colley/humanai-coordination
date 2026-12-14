"""Independently pinned households verify their own amount and the group totals."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from nacl import bindings as sodium

from humanai_coordination import consent, market
from humanai_coordination.messages import Identity, message_id

NOW = 1_900_000_000


@pytest.fixture
def group():
    hub, shop, *owners = [Identity.generate() for _ in range(5)]
    keys = tuple(a.public_key for a in owners)
    role = market.Round(
        "test",
        "diapers",
        "north",
        "GBP",
        NOW + 3600,
        hub.public_key,
        keys,
        (shop.public_key,),
        market.Pickup("store", NOW + 7200, NOW + 8000, 1),
        market.CostPool(90, 6),
        approval_keys=tuple(sorted(keys)),
    )
    return role, hub, shop, owners


def order(role, hub, shop, owners):
    seller = replace(role, buyers=(), pool=None)
    needs = [
        market.need(
            replace(role, buyers=(a.public_key,)),
            a,
            quantity=q,
            reference_unit_minor=29,
            max_unit_minor=28,
            now=NOW,
        )
        for a, q in zip(owners, (24, 18, 30), strict=True)
    ]
    request = market.request(role, hub, needs, now=NOW)
    supply = market.Supply("diapers", "north", "GBP", 100, 19, 4, ((1, 27),))
    quote = market.quote(seller, shop, request, supply, now=NOW)
    offers = market.propose(role, hub, needs, request, [quote], now=NOW)
    return needs, request, quote, offers


def approve(role, owners, needs, offers):
    return [
        market.approve(
            replace(role, buyers=(a.public_key,)), a, n, p, confirm=message_id(p), now=NOW
        )
        for a, n, p in zip(owners, needs, offers, strict=True)
    ]


def test_pinned_roster_binds_every_role_and_own_approval(group):
    role, hub, shop, owners = group
    needs, request, quote, offers = order(*group)
    for r in [
        role,
        replace(role, buyers=(owners[0].public_key,)),
        replace(role, buyers=(), pool=None),
    ]:
        assert market.Round.from_dict(r.to_dict()) == r
        assert r.terms["roster_id"] == role.terms["roster_id"]
    reviews = [
        market.review(replace(role, buyers=(a.public_key,)), n, p)
        for a, n, p in zip(owners, needs, offers, strict=True)
    ]
    assert [r["pool"]["share_minor"] for r in reviews] == [30, 18, 42]
    assert len({r["plan_id"] for r in reviews}) == 1
    decisions = approve(role, owners, needs, offers)
    packet = market.finalize(role, hub, needs, offers, decisions, now=NOW)
    proof = packet["payload"]["consent"]
    assert len(proof["approvals"]) == 3 and proof["plan_id"] == reviews[1]["plan_id"]
    assert (
        market.finalize(role, hub, needs, reversed(offers), reversed(decisions), now=NOW)
        == packet
    )
    with pytest.raises(ValueError):
        market.request(role, hub, needs[:2], now=NOW)
    with pytest.raises(ValueError):
        market.review(replace(role, approval_keys=()), needs[0], offers[0])
    with pytest.raises(ValueError):
        market.quote(
            replace(role, buyers=(), pool=None, approval_keys=()),
            shop,
            request,
            market.Supply("diapers", "north", "GBP", 100, 19, 4, ((1, 27),)),
            now=NOW,
        )


def test_coordinator_cannot_reassign_a_charge_after_committing(group):
    role, hub, _, owners = group
    needs, _, _, offers = order(*group)
    payload = deepcopy(offers[0]["payload"])
    payload["pool"]["share_minor"] += 1
    payload["pool"]["minimum_saving_minor"] -= 1
    changed = hub.sign("proposal", role.round_id, payload, owners[0].public_key)
    with pytest.raises(ValueError, match="committed amount"):
        market.review(role, needs[0], changed)


@pytest.mark.parametrize("opening", ["00" * 32, "ff" * 32])
def test_bad_opening(group, opening):
    role, hub, _, owners = group
    needs, _, _, offers = order(*group)
    payload = deepcopy(offers[0]["payload"])
    payload["plan"]["opening"] = opening
    changed = hub.sign("proposal", role.round_id, payload, owners[0].public_key)
    with pytest.raises(ValueError, match="canonical nonzero"):
        market.review(role, needs[0], changed)


@pytest.mark.parametrize(
    "corrupt,reason", [(False, "do not add up"), (True, "prime-order point")]
)
def test_owner_checks_all_amounts_even_with_a_fresh_plan_digest(group, corrupt, reason):
    role, hub, _, owners = group
    needs, _, quote, offers = order(*group)
    payload = deepcopy(offers[0]["payload"])
    plan = payload["plan"]
    vector = plan["commitments"]
    i = role.approval_keys.index(owners[1].public_key)
    one = sodium.crypto_scalarmult_ed25519_base_noclamp((1).to_bytes(32, "little"))
    vector[i] = (
        "00" * 32
        if corrupt
        else sodium.crypto_core_ed25519_add(bytes.fromhex(vector[i]), one).hex()
    )
    plan["plan_id"] = consent._plan_id(role, vector, quote)
    payload["pool"]["allocation_id"] = plan["plan_id"]
    changed = hub.sign("proposal", role.round_id, payload, owners[0].public_key)
    with pytest.raises(ValueError, match=reason):
        market.review(role, needs[0], changed)


def test_signatures_cannot_mix_across_reissued_offers_at_identical_prices(group):
    role, hub, _, owners = group
    needs, request, quote, offers = order(*group)
    second = market.propose(role, hub, needs, request, [quote], now=NOW)
    assert all(
        a["payload"]["plan"]["opening"] != b["payload"]["plan"]["opening"]
        for a, b in zip(offers, second, strict=True)
    )
    offers[-1] = second[-1]
    decisions = approve(role, owners, needs, offers)
    with pytest.raises(ValueError, match="same commitment vector"):
        market.finalize(role, hub, needs, offers, decisions, now=NOW)


@pytest.mark.parametrize("pickup", [False, True])
def test_reservation_excludes_openings_household_details_and_keys(group, pickup):
    role, hub, shop, owners = group
    if not pickup:
        role = replace(role, pickup=None, pool=None)
    needs, request, _, offers = order(role, hub, shop, owners)
    packet = market.finalize(
        role, hub, needs, offers, approve(role, owners, needs, offers), now=NOW
    )
    wire = json.dumps([request, packet])
    for field in (
        "opening",
        "commitments",
        "share_minor",
        "reference_unit_minor",
        "max_unit_minor",
        "expense_minor",
        *role.approval_keys,
    ):
        assert field not in wire
    with pytest.raises(ValueError):
        market.request(replace(role, approval_keys=()), hub, needs, now=NOW)
    different = (*role.approval_keys[:2], Identity.generate().public_key)
    with pytest.raises(ValueError):
        consent.checked_claims(
            replace(role, buyers=(), pool=None, approval_keys=different), packet
        )


def test_invitation_keys_are_valid_distinct_complete_and_sorted(group):
    role, hub, _, _ = group
    a, b, c = role.approval_keys
    assert replace(role, approval_keys=(c, b, a)) == role
    for keys in [[], [a], [a, b, b], [a, b], [a, b, "00" * 32], [a, b, hub.public_key]]:
        with pytest.raises(ValueError):
            market.Round.from_dict({**role.to_dict(), "approval_keys": keys})
    with pytest.raises(ValueError):
        replace(role, coordinator="00" * 32)


def test_roster_command_compares_invitation_across_roles_and_keeps_pool_local(
    group, tmp_path, capsys
):
    from humanai_coordination import cli

    role, _, _, owners = group
    path = tmp_path / "round.json"

    def check(view, expected=0):
        path.write_text(json.dumps(view.to_dict()), encoding="utf8")
        assert cli.main(["check-roster", "--round", str(path)]) == expected
        result = capsys.readouterr()
        assert not any(key in result.out for key in role.approval_keys)
        return json.loads(result.out) if not expected else result.err

    hub = check(role)
    buyer = check(replace(role, buyers=(owners[0].public_key,)))
    shop = check(replace(role, buyers=(), pool=None))
    assert hub == buyer and buyer["households"] == 3
    assert shop == {k: v for k, v in hub.items() if k != "household_agreement"}
    assert check(replace(role, region="west"))["public_agreement"] != buyer["public_agreement"]
    assert (
        check(replace(role, pool=market.CostPool(89, 6)))["household_agreement"]
        != buyer["household_agreement"]
    )
    assert check(replace(role, round_id="other"))["round_id"] != buyer["round_id"]
    assert "approval_keys" in check(replace(role, approval_keys=()), 1)
