"""Check authenticated rosters and one-use masks for aggregate demand."""

import json
import os
import pickle
from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
from dataclasses import replace
from threading import Barrier

import pytest

from humanai_coordination import consent, count_mask, market, private_sum
from humanai_coordination.messages import Identity, verify_message

NOW = 1_900_000_000
PRICE = 29
QUOTE = "01" * 32
QUANTITIES = (24, 18, 30)


def cohort(n=3):
    hub, shop, *owners = [Identity.generate() for _ in range(n + 2)]
    keys = tuple(owner.public_key for owner in owners)
    round_ = market.Round(
        "private",
        "diapers",
        "north",
        "GBP",
        NOW + 900,
        hub.public_key,
        keys,
        (shop.public_key,),
        market.Pickup("store", NOW + 1800, NOW + 2700, 1),
        market.CostPool(90, 6),
        approval_keys=keys,
    )
    return round_, owners


def ticket(round_, owner, comparison=PRICE):
    return private_sum.Ticket(
        replace(round_, buyers=(owner.public_key,)), owner, comparison, now=NOW
    )


@pytest.fixture
def group():
    round_, owners = cohort()
    tickets = [ticket(round_, a) for a in owners]
    return round_, owners, tickets, [t.enrollment for t in tickets]


def send(tickets, keys, values=QUANTITIES):
    return [
        t.contribute(reversed(keys), q, now=NOW) for t, q in zip(tickets, values, strict=True)
    ]


def test_independent_buyers_and_coordinator_recover_only_a_signed_total(group):
    round_, owners, tickets, keys = group
    assert all(t.quantity is None for t in tickets)
    with pytest.raises(ValueError):
        tickets[0].opening(QUOTE)
    values = send(tickets, keys)
    for t, a, q in zip(tickets, owners, QUANTITIES, strict=True):
        assert t.round.buyers == (a.public_key,) and t.owner is a
        assert t.comparison_minor == PRICE and t.quantity == q
        assert private_sum.total(t.round, PRICE, keys, reversed(values), now=NOW) == 72
    assert private_sum.total(round_, PRICE, keys, values, now=NOW) == 72
    for collection, kind, fields in (
        (keys, "demand-enrollment", {"context", "public_key"}),
        (values, "masked-demand", {"transcript", "masked"}),
    ):
        for a, msg in zip(owners, collection, strict=True):
            packet = verify_message(msg, expected_sender=a.public_key)
            assert packet["recipient"] is None and packet["kind"] == kind
            assert packet["payload"].keys() == fields
            assert all(
                field not in json.dumps(packet)
                for field in ("quantity", "cap_minor", "share_minor", "secret", "opening")
            )
    assert len({v["payload"]["transcript"] for v in values}) == 1
    shares = [30, 18, 42]
    openings = []
    for quote in (QUOTE, "02" * 32):
        masks = [t.opening(quote) for t in tickets]
        assert all(type(m) is bytes and len(m) == 32 and any(m) for m in masks)
        assert masks == [t.opening(quote) for t in tickets]
        points = tuple(
            consent._commit(q, f, m) for q, f, m in zip(QUANTITIES, shares, masks, strict=True)
        )
        assert consent._sum(points) == consent._amount(72, 90)
        openings.append(masks)
    assert all(a != b for a, b in zip(*openings, strict=True))


def test_retries_are_exact_and_detached(group):
    _, owners, tickets, keys = group
    t = tickets[0]
    keys[0]["payload"].clear()
    keys[0] = t.enrollment
    first = t.contribute(keys, 24, now=NOW)
    expected = deepcopy(first)
    first["payload"].clear()
    assert expected == t.contribute(reversed(keys), 24, now=NOW + 1)
    with pytest.raises(ValueError):
        t.contribute(keys, 25, now=NOW)
    changed = [keys[0], ticket(tickets[1].round, owners[1]).enrollment, keys[2]]
    with pytest.raises(ValueError):
        t.contribute(changed, 24, now=NOW)
    assert t.contribute(keys, 24, now=NOW) == expected


def test_concurrent_distinct_quantities_use_one_mask_once(group):
    _, _, tickets, keys = group
    t = tickets[0]
    start = Barrier(6)

    def invoke(n):
        start.wait(timeout=10)
        try:
            return n, t.contribute(keys, n, now=NOW)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        successes = [pair for pair in pool.map(invoke, [1, 2, 3] * 2) if pair]
    assert len(successes) == 2
    assert all(s == (t.quantity, t.contribute(keys, t.quantity, now=NOW)) for s in successes)


def test_ticket_cannot_be_copied_serialized_or_reused_after_fork(group, monkeypatch):
    _, _, tickets, keys = group
    t = tickets[0]
    for duplicate in (copy, deepcopy, pickle.dumps):
        with pytest.raises(TypeError):
            duplicate(t)
    for prop in ("owner", "quantity", "total", "comparison_minor", "round", "enrollment"):
        with pytest.raises(AttributeError):
            setattr(t, prop, None)
    pid = os.getpid()
    with monkeypatch.context() as m:
        m.setattr(os, "getpid", lambda: pid + 1)
        with pytest.raises(ValueError):
            t.contribute(keys, 1, now=NOW)
    assert t.quantity is None


@pytest.mark.parametrize("size", [3, 100])
def test_minimum_total_and_maximum_group(size):
    round_, owners = cohort(size)
    tickets = [ticket(round_, a) for a in owners]
    keys = [t.enrollment for t in tickets]
    values = send(tickets, keys, [1] * size)
    assert private_sum.total(round_, PRICE, keys, values, now=NOW) == size
    assert consent._sum(
        tuple(consent._commit(1, 0, t.opening(QUOTE)) for t in tickets)
    ) == consent._amount(size, 0)


def sign_as(owner, message, **changes):
    return owner.sign(message["kind"], message["round_id"], {**message["payload"], **changes})


def shift(owner, message, delta):
    return sign_as(
        owner, message, masked=(message["payload"]["masked"] + delta) % count_mask._MODULUS
    )


def test_verification_pins_signed_counts_even_if_alternative_has_same_sum(group):
    round_, owners, tickets, keys = group
    t = tickets[0]
    assert t.total is None
    with pytest.raises(ValueError):
        t.verify_total([], now=NOW)
    counts = send(tickets, keys)
    replaced = [shift(owners[0], counts[0], 1), *counts[1:]]
    with pytest.raises(ValueError):
        t.verify_total(replaced, now=NOW)
    assert t.total is None
    assert t.verify_total(counts, now=NOW) == 72
    assert t.total == 72
    same_sum = [counts[0], shift(owners[1], counts[1], 1), shift(owners[2], counts[2], -1)]
    assert private_sum.total(round_, PRICE, keys, same_sum, now=NOW) == 72
    for changes in [same_sum, same_sum[:2] + counts[-1:]]:
        with pytest.raises(ValueError):
            t.verify_total(changes, now=NOW)
    expected = deepcopy(counts)
    counts[1]["payload"].clear()
    assert t.verify_total(reversed(expected), now=NOW) == 72


def test_verify_total_race_pins_one_set(group):
    _, owners, tickets, keys = group
    t = tickets[0]
    counts = send(tickets, keys)
    barrier = Barrier(2)

    def attempt(delta):
        messages = [*counts[:2], shift(owners[2], counts[2], delta)]
        barrier.wait(timeout=10)
        try:
            return t.verify_total(messages, now=NOW)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(attempt, [0, 1]))
    assert t.total in (72, 73) and result.count(t.total) == result.count(None) == 1


def test_wrong_membership_and_malformed_enrollments_fail_before_consumption(group):
    round_, owners, tickets, keys = group
    t = tickets[0]
    other = Identity.generate()
    fresh = ticket(round_, owners[0])
    parcel = keys[0]["payload"]
    bad_public = [
        "00" * 32,
        "ff" * 32,
        "A1" * 32,
        "01" + "00" * 31,
        False,
        None,
        keys[2]["payload"]["public_key"],
    ]
    for bad in [
        None,
        [],
        keys[:2],
        [*keys, keys[2]],
        [*keys[:2], keys[1]],
        [fresh.enrollment, *keys[1:]],
        [other.sign("demand-enrollment", round_.round_id, parcel), *keys[1:]],
        [
            owners[0].sign("demand-enrollment", round_.round_id, parcel, owners[1].public_key),
            *keys[1:],
        ],
        [owners[0].sign("different", round_.round_id, parcel), *keys[1:]],
        [sign_as(owners[0], keys[0], extra=1), *keys[1:]],
        [{**keys[0], "signature": "00" * 64}, *keys[1:]],
        *[[keys[0], sign_as(owners[1], keys[1], public_key=k), keys[2]] for k in bad_public],
    ]:
        with pytest.raises(ValueError):
            t.contribute(bad, 24, now=NOW)
    assert t.quantity is None
    counts = send(tickets, keys)
    with pytest.raises(ValueError):
        private_sum.total(round_, PRICE, [fresh.enrollment, *keys[1:]], counts, now=NOW)


def test_messages_bind_round_comparison_roster_and_pool(group):
    round_, owners, tickets, keys = group
    counts = send(tickets, keys)
    alternate = Identity.generate().public_key
    changed = (*round_.buyers[:2], alternate)
    for role in [
        replace(round_, round_id="other"),
        replace(round_, coordinator=alternate),
        replace(round_, suppliers=(alternate,)),
        replace(round_, region="south"),
        replace(round_, pool=market.CostPool(89, 6)),
        replace(round_, pickup=replace(round_.pickup, site="other")),
        replace(round_, expires_at=round_.expires_at - 1),
        replace(round_, buyers=changed, approval_keys=changed),
    ]:
        with pytest.raises(ValueError):
            private_sum.total(role, PRICE, keys, counts, now=NOW)
        with pytest.raises(ValueError):
            ticket(role, owners[0]).contribute(keys, 24, now=NOW)
    with pytest.raises(ValueError):
        private_sum.total(round_, PRICE - 1, keys, counts, now=NOW)
    with pytest.raises(ValueError):
        ticket(round_, owners[0], PRICE - 1).contribute(keys, 24, now=NOW)


def test_invalid_signed_counts_and_impossible_total(group):
    round_, owners, tickets, keys = group
    counts = send(tickets, keys)
    a = owners[1]
    m = counts[1]
    invalid = [
        None,
        [],
        counts[:2],
        counts + [m],
        counts[:2] + [m],
        keys,
        *[
            [counts[0], wrong, counts[2]]
            for wrong in [
                sign_as(a, m, extra=1),
                sign_as(a, m, transcript=QUOTE),
                sign_as(Identity.generate(), m),
                {**m, "signature": "00" * 64},
                a.sign("masked-demand", round_.round_id, m["payload"], round_.coordinator),
                shift(a, m, 2 - 72),
                shift(a, m, market._MAX_UNITS + 1 - 72),
                *[
                    sign_as(a, m, masked=number)
                    for number in (False, True, "45", None, -1, count_mask._MODULUS)
                ],
            ]
        ],
    ]
    for malformed in invalid:
        with pytest.raises(ValueError):
            private_sum.total(round_, PRICE, keys, malformed, now=NOW)
    # A local ticket has an additional lower bound from its own unmasked count.
    impossible = [counts[0], shift(a, m, 25 - 72), counts[2]]
    with pytest.raises(ValueError):
        tickets[0].verify_total(impossible, now=NOW)


def test_expiry_and_invalid_input(group):
    round_, owners, tickets, keys = group
    t = tickets[0]
    for value in (0, False, True, None, 2.0, market._MAX_UNITS + 1):
        with pytest.raises(ValueError):
            t.contribute(keys, value, now=NOW)
    for price in (True, 1, None, 3.0, market._MAX_UNIT_MINOR + 1):
        with pytest.raises(ValueError):
            ticket(round_, owners[0], price)
    counts = send(tickets, keys)
    for when in (round_.expires_at, round_.expires_at + 1, float("nan"), False, -1, "now"):
        with pytest.raises(ValueError):
            private_sum.Ticket(round_, owners[0], PRICE, now=when)
        with pytest.raises(ValueError):
            t.contribute(keys, 24, now=when)
        with pytest.raises(ValueError):
            t.verify_total(counts, now=when)
        with pytest.raises(ValueError):
            private_sum.total(round_, PRICE, keys, counts, now=when)
    for bad in (True, None, QUOTE[:-1], "gg" * 32, "AA" * 32):
        with pytest.raises(ValueError):
            t.opening(bad)


def test_pin_all_households_excluding_shop_and_nonmembers(group):
    round_, owners, tickets, keys = group
    counts = send(tickets, keys)
    for role in (
        cohort(2)[0],
        replace(round_, approval_keys=()),
        replace(round_, buyers=(), pool=None),
    ):
        with pytest.raises(ValueError):
            private_sum.Ticket(role, owners[0], PRICE, now=NOW)
        with pytest.raises(ValueError):
            private_sum.total(role, PRICE, keys, counts, now=NOW)
    with pytest.raises(ValueError):
        private_sum.Ticket(tickets[0].round, owners[1], PRICE, now=NOW)
    with pytest.raises(ValueError):
        private_sum.Ticket(round_, Identity.generate(), PRICE, now=NOW)
    assert private_sum.Ticket(round_, owners[0], PRICE, now=NOW).owner is owners[0]


YES = (True, True, True)


@pytest.fixture
def verified(group):
    _, _, tickets, keys = group
    values = send(tickets, keys)
    for t in tickets:
        assert t.verify_total(values, now=NOW) == 72
    return group


@pytest.mark.parametrize(
    ("votes", "result"),
    [
        ([YES, YES, YES], YES),
        ([(False, True, True), (True, True, False), YES], (False, True, False)),
        ([(False, True, False), (False, False, True), YES], (False, False, False)),
    ],
)
def test_vote_unanimity_context_and_exact_retries(verified, votes, result):
    _, owners, tickets, _ = verified
    assert private_sum.RULES == ("benchmark", "weighted", "equal")
    ballots = [t.vote(QUOTE, accepts, now=NOW) for t, accepts in zip(tickets, votes, strict=True)]
    assert len({m["payload"]["context"] for m in ballots}) == 1
    for ticket, owner, msg, accepts in zip(tickets, owners, ballots, votes, strict=True):
        packet = verify_message(msg, expected_sender=owner.public_key)
        assert packet["kind"] == "masked-vote" and packet["recipient"] is None
        assert packet["payload"].keys() == {"context", "slots"}
        slots = packet["payload"]["slots"]
        assert len(slots) == 3 and all(len(s) == 32 and int(s, 16) >= 0 for s in slots)
        assert ticket.options(QUOTE, ballots, now=NOW) == result
        assert ticket.options(QUOTE, reversed(ballots), now=NOW + 1) == result
        assert ticket.vote(QUOTE, accepts, now=NOW + 1) == msg
    before = deepcopy(ballots)
    ballots[0]["payload"]["slots"][0] = "99" * 16
    assert tickets[0].vote(QUOTE, votes[0], now=NOW) == before[0]
    assert tickets[0].options(QUOTE, before, now=NOW) == result


def test_vote_bound_to_verified_counts_and_quote(group):
    _, owners, tickets, keys = group
    a, b, c = tickets
    counts = send(tickets, keys)
    with pytest.raises(ValueError):
        a.vote(QUOTE, YES, now=NOW)
    with pytest.raises(ValueError):
        a.options(QUOTE, [], now=NOW)
    # One signer supplied a conflicting quantity to a different client.
    a.verify_total(counts, now=NOW)
    b.verify_total([*counts[:2], shift(owners[2], counts[2], 1)], now=NOW)
    c.verify_total(counts, now=NOW)
    x = a.vote(QUOTE, YES, now=NOW)
    y = b.vote(QUOTE, YES, now=NOW)
    z = c.vote(QUOTE, YES, now=NOW)
    assert x["payload"]["context"] != y["payload"]["context"]
    with pytest.raises(ValueError):
        a.options(QUOTE, [x, y, z], now=NOW)


def test_voting_rejects_invalid_inputs_and_other_quotes(verified):
    role, _, tickets, _ = verified
    t = tickets[0]
    for invalid in (
        [True] * 3,
        (True, False, 1),
        (True, False),
        (*YES, False),
        (False, False, None),
        None,
    ):
        with pytest.raises(ValueError):
            t.vote(QUOTE, invalid, now=NOW)
    with pytest.raises(ValueError):
        t.options(QUOTE, [], now=NOW)
    with pytest.raises(ValueError):
        t.vote(QUOTE, YES, now=role.expires_at)
    with pytest.raises(ValueError):
        t.vote("GG" * 32, YES, now=NOW)
    distinct = "02" * 32
    ballots = [
        tk.vote(q, YES, now=NOW) for q, tk in zip((QUOTE, QUOTE, distinct), tickets, strict=True)
    ]
    with pytest.raises(ValueError):
        t.vote(distinct, YES, now=NOW)
    with pytest.raises(ValueError):
        t.vote(QUOTE, (True, False, True), now=NOW)
    with pytest.raises(ValueError):
        t.options(QUOTE, ballots, now=NOW)
    with pytest.raises(ValueError):
        t.options(distinct, ballots, now=NOW)


def test_malformed_votes_and_conflicting_ballots(verified):
    role, owners, tickets, _ = verified
    a, b, c = [t.vote(QUOTE, YES, now=NOW) for t in tickets]
    t = tickets[0]
    replacement = sign_as(owners[1], b, slots=["01" * 16] * 3)
    invalid = [
        [],
        [a, b],
        [a, b, b],
        [a, b, c, a],
        [a, b, {**c, "signature": "00" * 64}],
        [sign_as(owners[0], a, slots=["00" * 16] * 3), b, c],
        [a, sign_as(owners[1], b, context="aa" * 32), c],
        [a, sign_as(owners[1], b, other=True), c],
    ]
    for slots in (
        [],
        1,
        "00" * 16,
        ["00" * 16] * 4,
        *[
            [v, "00" * 16, "01" * 16]
            for v in (True, None, 42, "0" * 31, "A" * 32, "g" * 32, " " + "0" * 31)
        ],
    ):
        invalid.append([a, sign_as(owners[1], b, slots=slots), c])
    for messages in invalid:
        with pytest.raises(ValueError):
            t.options(QUOTE, messages, now=NOW)
    with pytest.raises(ValueError):
        t.options(QUOTE, [a, b, c], now=role.expires_at)
    assert t.options(QUOTE, [a, b, c], now=NOW) == YES
    with pytest.raises(ValueError):
        t.options(QUOTE, [a, replacement, c], now=NOW)
    assert t.options(QUOTE, [b, c, a], now=NOW) == YES


def test_zero_rejection_value_still_blocks_the_vetoing_client(verified, monkeypatch):
    # Force the improbable zero collision, where the aggregate alone appears unanimous.
    monkeypatch.setattr(private_sum.secrets, "randbits", lambda bits: 0)
    _, _, tickets, _ = verified
    votes = [(False, True, False), YES, YES]
    ballots = [t.vote(QUOTE, v, now=NOW) for t, v in zip(tickets, votes, strict=True)]
    assert tickets[0].options(QUOTE, ballots, now=NOW) == votes[0]


def test_concurrent_votes_issue_one_signed_response(verified):
    t = verified[2][0]
    barrier = Barrier(4)

    def race(choice):
        barrier.wait(timeout=10)
        try:
            return t.vote(QUOTE, (choice, True, False), now=NOW)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        messages = [m for m in pool.map(race, [True, True, False, False]) if m]
    assert len(messages) == 2 and messages[0] == messages[1]


def test_interrupted_signer_cannot_reuse_masks_for_a_different_vote(verified, monkeypatch):
    _, owners, tickets, _ = verified
    t = tickets[0]
    original = owners[0].sign
    signed = []

    def interrupt(*args, **kwargs):
        signed.append(original(*args, **kwargs))
        raise RuntimeError("simulated interruption")

    with monkeypatch.context() as m:
        m.setattr(owners[0], "sign", interrupt)
        with pytest.raises(RuntimeError):
            t.vote(QUOTE, (False, True, True), now=NOW)
    with pytest.raises(ValueError):
        t.vote(QUOTE, YES, now=NOW)
    assert t.vote(QUOTE, (False, True, True), now=NOW) == signed[0]


def test_replacing_local_signer_after_contributing_stops_voting(verified, monkeypatch):
    _, owners, tickets, _ = verified
    monkeypatch.setattr(owners[0], "_key", owners[1]._key)
    with pytest.raises(ValueError):
        tickets[0].vote(QUOTE, YES, now=NOW)


def test_zero_commitment_opening_aborts(verified, monkeypatch):
    def zero(*_):
        yield True, bytes(64)

    monkeypatch.setattr(private_sum.Ticket, "_pads", zero)
    with pytest.raises(ValueError, match="Zero opening"):
        verified[2][0].opening(QUOTE)
