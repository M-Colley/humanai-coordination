"""Pool a common need, compare offers, and verify all owner approvals."""

from dataclasses import asdict, dataclass
from hashlib import sha256
from re import fullmatch
from time import time

from . import sharing
from .messages import Identity, _canonical, message_id, verify_message
from .pickup import PickupFloor, PickupPriceUnavailable, supplier_minimum

_SLUG = r"[a-z0-9][a-z0-9._-]{0,63}"
_PUBLIC_KEY = r"[0-9a-f]{64}"
_MAX_UNITS = 10_000
_MAX_UNIT_MINOR = 10_000_000
_MAX_PICKUP_TIME = 32_535_215_999  # Last UTC second supported by datetime on Windows.
_TERM_MESSAGES = {"request", "quote", "reservation", "receipt"}


def _integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Choose a supported {label}.")
    return value


def _shape(payload, *keys):
    if not isinstance(payload, dict) or set(payload) != set(keys):
        raise ValueError("Unexpected message or configuration fields.")
    return payload


def _slug(value, label):
    if not isinstance(value, str) or fullmatch(_SLUG, value) is None:
        raise ValueError(f"Use a short lowercase identifier for the {label}.")
    return value


def _key(value):
    if not isinstance(value, str) or fullmatch(_PUBLIC_KEY, value) is None:
        raise ValueError("A peer requires its pinned Ed25519 public key.")
    return value


@dataclass(frozen=True)
class Pickup:
    site: str
    starts_at: int
    ends_at: int
    handoffs: int
    previous_round_id: str | None = None

    def __post_init__(self):
        _slug(self.site, "pickup site")
        _integer(self.starts_at, 1, _MAX_PICKUP_TIME - 1, "pickup start time")
        _integer(self.ends_at, self.starts_at + 1, _MAX_PICKUP_TIME, "pickup end time")
        _integer(self.handoffs, 1, 100, "number of pickup handoffs")
        if self.previous_round_id is not None:
            _slug(self.previous_round_id, "previous round ID")

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Expected pickup terms with a site, time window and handoffs.")
        fields = {"previous_round_id": None, **data}
        _shape(fields, "site", "starts_at", "ends_at", "handoffs", "previous_round_id")
        return cls(**fields)

    def _check_round(self, round_id, expires_at):
        if self.starts_at < expires_at:
            raise ValueError("Pickup must start at or after the round deadline.")
        if self.previous_round_id == round_id:
            raise ValueError("The previous round must have a different ID.")


def _signed_pickup(data, round_id, expires_at):
    pickup = Pickup.from_dict(data)
    _shape(data, "site", "starts_at", "ends_at", "handoffs", "previous_round_id")
    pickup._check_round(round_id, expires_at)
    return pickup


class NoAffordablePlan(ValueError):
    """The signed quote leaves too little for an acceptable expense split."""


@dataclass(frozen=True)
class CostPool:
    """One group expense and the largest shortfall the households plan for."""

    expense_minor: int
    shortfall_units: int

    def __post_init__(self):
        _integer(self.expense_minor, 0, _MAX_UNITS * _MAX_UNIT_MINOR, "shared expense")
        _integer(self.shortfall_units, 0, _MAX_UNITS, "planning shortfall")

    @classmethod
    def from_dict(cls, data):
        return cls(**_shape(data, "expense_minor", "shortfall_units"))


@dataclass(frozen=True)
class Round:
    round_id: str
    sku: str
    region: str
    currency: str
    expires_at: int
    coordinator: str
    buyers: tuple[str, ...]
    suppliers: tuple[str, ...]
    pickup: Pickup | None = None
    pool: CostPool | None = None
    approval_keys: tuple[str, ...] = ()

    def __post_init__(self):
        for label in ("round_id", "sku", "region"):
            _slug(getattr(self, label), label)
        if not isinstance(self.currency, str) or fullmatch(r"[A-Z]{3}", self.currency) is None:
            raise ValueError("Use a three-letter uppercase currency code.")
        _integer(self.expires_at, 1, 2**53 - 1, "round deadline")
        if not isinstance(self.buyers, tuple) or len(self.buyers) > 100:
            raise ValueError("Pin up to 100 buyer agents for this role.")
        if not isinstance(self.suppliers, tuple) or not 1 <= len(self.suppliers) <= 20:
            raise ValueError("Pin one to 20 supplier agents.")
        peers = (_key(self.coordinator), *map(_key, self.buyers), *map(_key, self.suppliers))
        if len(set(peers)) != len(peers):
            raise ValueError("Each participant and role needs a distinct key.")
        if self.approval_keys != ():
            from . import consent

            consent.validate_roster(self)
            object.__setattr__(self, "approval_keys", tuple(sorted(self.approval_keys)))
        if self.pickup is not None:
            if not isinstance(self.pickup, Pickup):
                raise ValueError("Use validated pickup terms for this round.")
            self.pickup._check_round(self.round_id, self.expires_at)
        if self.pool is not None and (
            not isinstance(self.pool, CostPool)
            or self.pickup is None
            or self.pickup.handoffs != 1
            or not self.buyers
        ):
            raise ValueError("Share expenses only among buyers arranging one pickup.")

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Expected a round configuration object.")
        config = {"pickup": None, "pool": None, "approval_keys": [], **data}
        _shape(
            config,
            "round_id",
            "sku",
            "region",
            "currency",
            "expires_at",
            "coordinator",
            "buyers",
            "suppliers",
            "pickup",
            "pool",
            "approval_keys",
        )
        if not all(isinstance(config[k], list) for k in ("buyers", "suppliers", "approval_keys")):
            raise ValueError("Supply lists of buyer and supplier public keys.")
        if "approval_keys" in data and not config["approval_keys"]:
            raise ValueError("Pin two to 100 household keys or omit approval_keys.")
        config["approval_keys"] = tuple(config["approval_keys"])
        config["buyers"] = tuple(config["buyers"])
        config["suppliers"] = tuple(config["suppliers"])
        if config["pickup"] is not None:
            config["pickup"] = Pickup.from_dict(config["pickup"])
        if config["pool"] is not None:
            config["pool"] = CostPool.from_dict(config["pool"])
        return cls(**config)

    def to_dict(self):
        """Return JSON-ready round configuration, including pickup terms when present."""
        config = asdict(self)
        if self.approval_keys:
            config["approval_keys"] = list(self.approval_keys)
        else:
            config.pop("approval_keys")
        config["buyers"] = list(self.buyers)
        config["suppliers"] = list(self.suppliers)
        if self.pickup is None:
            config.pop("pickup")
        if self.pool is None:
            config.pop("pool")
        return config

    @property
    def terms(self):
        terms = {
            "sku": self.sku,
            "region": self.region,
            "currency": self.currency,
            "expires_at": self.expires_at,
        }
        if self.pickup is not None:
            terms["pickup"] = asdict(self.pickup)
        if self.approval_keys:
            from . import consent

            terms["roster_id"] = consent.roster_id(self.approval_keys)
        return terms

    def require_open(self, now=None):
        if now is not None and (type(now) not in (float, int) or not 0 <= now <= 2**53 - 1):
            raise ValueError("Use a valid timestamp for this round.")
        if (time() if now is None else now) >= self.expires_at:
            raise ValueError("This coordination round has expired.")


def _agreement(round_, *, supplier=False):
    # Only the coordinator and households agree on how to divide their expenses.
    return sha256(
        _canonical(
            {
                **round_.terms,
                **({"pool": asdict(round_.pool)} if round_.pool and not supplier else {}),
                "coordinator": round_.coordinator,
                "suppliers": sorted(round_.suppliers),
            }
        )
    ).hexdigest()


@dataclass(frozen=True)
class Supply:
    sku: str
    region: str
    currency: str
    stock: int
    unit_cost_minor: int
    minimum_margin_minor: int
    tiers: tuple[tuple[int, int], ...]
    pickup_floor: PickupFloor | None = None

    @classmethod
    def from_dict(cls, data):
        keys = (
            "sku",
            "region",
            "currency",
            "stock",
            "unit_cost_minor",
            "minimum_margin_minor",
            "tiers",
        )
        if isinstance(data, dict) and "pickup_floor" in data:
            keys += ("pickup_floor",)
        _shape(data, *keys)
        rows = data["tiers"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
            raise ValueError("Supply one to 20 volume price tiers.")
        tiers = []
        for row in rows:
            _shape(row, "minimum_quantity", "unit_minor")
            tiers.append((row["minimum_quantity"], row["unit_minor"]))
        floor = data.get("pickup_floor")
        return cls(
            **{
                **data,
                "tiers": tuple(tiers),
                "pickup_floor": None if floor is None else PickupFloor.from_dict(floor),
            }
        )

    def __post_init__(self):
        _slug(self.sku, "supplier item")
        _slug(self.region, "supplier region")
        if not isinstance(self.currency, str) or fullmatch(r"[A-Z]{3}", self.currency) is None:
            raise ValueError("Use a three-letter uppercase currency code.")
        _integer(self.stock, 1, _MAX_UNITS, "stock")
        _integer(self.unit_cost_minor, 0, _MAX_UNIT_MINOR, "unit cost")
        _integer(self.minimum_margin_minor, 1, _MAX_UNIT_MINOR, "minimum unit margin")
        if self.pickup_floor is not None and not isinstance(self.pickup_floor, PickupFloor):
            raise ValueError("Use a supplier pickup floor policy.")
        if not 1 <= len(self.tiers) <= 20:
            raise ValueError("Supply one to 20 volume price tiers.")
        previous_quantity = 0
        previous_price = _MAX_UNIT_MINOR
        for quantity, price in self.tiers:
            _integer(quantity, previous_quantity + 1, self.stock, "tier quantity")
            _integer(
                price,
                self.unit_cost_minor + self.minimum_margin_minor,
                previous_price,
                "tier price",
            )
            previous_quantity, previous_price = quantity, price

    def price(self, round_, units):
        if (self.sku, self.region, self.currency) != (round_.sku, round_.region, round_.currency):
            raise ValueError("The supplier policy covers a different item, region, or currency.")
        if not self.tiers[0][0] <= units <= self.stock:
            raise ValueError("The requested quantity is outside the supplier's offer.")
        price = next(price for minimum, price in reversed(self.tiers) if units >= minimum)
        return max(price, self._pickup_minimum(round_, units))

    def _pickup_minimum(self, round_, units):
        floor = self.pickup_floor
        if floor is None:
            return 0
        if round_.pickup is None:
            raise PickupPriceUnavailable(
                "The supplier pickup floor requires agreed pickup terms."
            )
        minimum = supplier_minimum(
            units,
            self.unit_cost_minor,
            self.minimum_margin_minor,
            floor.outside_surplus_minor,
            round_.pickup.handoffs,
            floor.handling_minor,
            floor.minimum_gain_minor,
            shortfall_units=floor.shortfall_units,
        )
        if minimum > _MAX_UNIT_MINOR:
            raise PickupPriceUnavailable("The pickup floor exceeds the supported unit price.")
        return minimum


def _read(round_, message, kind, senders, recipient):
    envelope = verify_message(message, expected_recipient=recipient)
    if (
        envelope["sender"] not in senders
        or envelope["recipient"] != recipient
        or envelope["kind"] != kind
        or envelope["round_id"] != round_.round_id
    ):
        raise ValueError(f"Expected an authorized {kind} for this round and recipient.")
    payload = envelope["payload"]
    if kind == "need":
        if round_.pickup is None and not round_.approval_keys:
            if "agreement" in payload:
                raise ValueError("This need belongs to a pickup agreement.")
        elif payload.pop("agreement", None) != _agreement(round_):
            raise ValueError(
                "This need does not match the agreed pickup terms and supplier roster."
            )
    if kind in _TERM_MESSAGES:
        deadline = _integer(payload.get("expires_at"), 1, 2**53 - 1, "signed round deadline")
        pickup = (
            _signed_pickup(payload["pickup"], round_.round_id, deadline)
            if "pickup" in payload
            else None
        )
        if pickup != round_.pickup:
            raise ValueError("The signed pickup terms differ from the agreed round.")
    return payload


def _sign(round_, owner: Identity, peers, kind, payload, recipient=None):
    if owner.public_key not in peers:
        raise ValueError(f"This identity cannot sign a {kind} for this round.")
    if kind == "need" and (round_.pickup is not None or round_.approval_keys):
        payload = {**payload, "agreement": _agreement(round_)}
    return owner.sign(kind, round_.round_id, payload, recipient=recipient)


def _need(payload):
    _shape(payload, "quantity", "reference_unit_minor", "max_unit_minor")
    _integer(payload["quantity"], 1, _MAX_UNITS, "requested quantity")
    reference = _integer(payload["reference_unit_minor"], 2, _MAX_UNIT_MINOR, "reference price")
    _integer(payload["max_unit_minor"], 1, reference - 1, "price cap below the reference price")
    return payload


def need(round_, owner, *, quantity, reference_unit_minor, max_unit_minor, now=None):
    round_.require_open(now)
    payload = _need(
        {
            "quantity": quantity,
            "reference_unit_minor": reference_unit_minor,
            "max_unit_minor": max_unit_minor,
        }
    )
    return _sign(round_, owner, round_.buyers, "need", payload, round_.coordinator)


def _needs(round_, messages):
    result = {}
    for message in messages:
        payload = _need(_read(round_, message, "need", round_.buyers, round_.coordinator))
        sender = message["sender"]
        if sender in result:
            raise ValueError("Supply exactly one need per buyer.")
        result[sender] = payload
    if round_.approval_keys and set(result) != set(round_.approval_keys):
        raise ValueError("Every household in the pinned roster must contribute one need.")
    if len(result) < 2:
        raise ValueError("At least two buyers must opt into an aggregate request.")
    _integer(sum(need["quantity"] for need in result.values()), 2, _MAX_UNITS, "group quantity")
    return result


def _aggregate(round_, needs):
    return {**round_.terms, "quantity": sum(need["quantity"] for need in needs.values())}


def request(round_, coordinator, messages, *, now=None):
    round_.require_open(now)
    return _sign(
        round_,
        coordinator,
        (round_.coordinator,),
        "request",
        _aggregate(round_, _needs(round_, messages)),
    )


def _request(round_, request_message):
    payload = _read(round_, request_message, "request", (round_.coordinator,), None)
    _shape(payload, *round_.terms, "quantity")
    if any(payload[key] != value for key, value in round_.terms.items()):
        raise ValueError("The request's published terms differ from the agreed round.")
    _integer(payload["quantity"], 2, _MAX_UNITS, "group quantity")
    return payload


def quote(round_, supplier, request_message, supply, *, now=None):
    round_.require_open(now)
    scope = _request(round_, request_message)
    payload = {
        **scope,
        "request_id": message_id(request_message),
        "unit_minor": supply.price(round_, scope["quantity"]),
    }
    return _sign(round_, supplier, round_.suppliers, "quote", payload, round_.coordinator)


def _quote(round_, request_message, quote_message):
    scope = _request(round_, request_message)
    payload = _read(round_, quote_message, "quote", round_.suppliers, round_.coordinator)
    _shape(payload, *scope, "request_id", "unit_minor")
    if any(payload[key] != value for key, value in scope.items()) or payload[
        "request_id"
    ] != message_id(request_message):
        raise ValueError("The quote belongs to a different aggregate request.")
    _integer(payload["unit_minor"], 1, _MAX_UNIT_MINOR, "all-in quoted unit price")
    return payload


def _share(pool, need, unit, charge, commitment):
    """Each buyer can verify its own conditional minimum with its signed need."""
    _integer(charge, 0, pool.expense_minor, "expense share")
    saving = sharing.floor_gain(need, unit, pool.shortfall_units) - charge
    if saving < 1:
        raise NoAffordablePlan("The expense split leaves this household without a saving.")
    return {
        **asdict(pool),
        "share_minor": charge,
        "minimum_units": need["quantity"] - pool.shortfall_units,
        "minimum_saving_minor": saving,
        "allocation_id": _key(commitment),
    }


def _distribution(round_, cohort, quote):
    if round_.pool is None:
        return {}
    pool = round_.pool
    unit = quote["payload"]["unit_minor"]
    shares = sharing.allocate(cohort, unit, pool.expense_minor, pool.shortfall_units)
    if shares is None:
        raise NoAffordablePlan("No expense split keeps every household ahead at this price.")
    # Commit to one plan without sending peers' needs, prices or charges to each buyer.
    plan = {"quote": message_id(quote), "pool": asdict(pool), "needs": cohort, "shares": shares}
    commitment = sha256(b"humanai-coordination/expense-split/v1\0" + _canonical(plan)).hexdigest()
    return {
        owner: _share(pool, need, unit, shares[owner], commitment)
        for owner, need in cohort.items()
    }


def _check_distribution(round_, cohort, proposals):
    """Reproduce the exact division before reservation and when checking a pickup."""
    if round_.pool is None:
        return
    quote = next(iter(proposals.values()))["payload"]["quote"]
    expected = _distribution(round_, cohort, quote)
    for owner, record in expected.items():
        if round_.approval_keys:
            record["allocation_id"] = proposals[owner]["payload"]["plan"]["plan_id"]
        if proposals[owner]["payload"].get("pool") != record:
            raise ValueError("All households must approve the same computed expense split.")


def _review_payload(
    need_message_id,
    buyer_need,
    request_message,
    quote_message,
    quote_payload,
    *,
    pool=None,
    plan=None,
):
    unit = quote_payload["unit_minor"]
    if unit > buyer_need["max_unit_minor"]:
        raise ValueError("The quote exceeds a participating buyer's approved price cap.")
    quantity = buyer_need["quantity"]
    return {
        "need_id": need_message_id,
        "quantity": quantity,
        "unit_minor": unit,
        "total_minor": quantity * unit,
        "savings_minor": quantity * (buyer_need["reference_unit_minor"] - unit),
        "request": request_message,
        "quote": quote_message,
        **({"pool": pool} if pool is not None else {}),
        **({"plan": plan} if plan is not None else {}),
    }


def propose(round_, coordinator, needs, request_message, quotes, *, now=None):
    """Return one same-price offer per buyer after choosing the lowest valid complete quote."""
    round_.require_open(now)
    messages = list(needs)
    cohort = _needs(round_, messages)
    if _request(round_, request_message) != _aggregate(round_, cohort):
        raise ValueError("The signed needs differ from the aggregate request.")
    cap = min(p["max_unit_minor"] for p in cohort.values())
    offers = {}
    for candidate in quotes:
        terms = _quote(round_, request_message, candidate)
        supplier = candidate["sender"]
        if supplier in offers:
            raise ValueError("Supply exactly one quote per supplier.")
        offers[supplier] = (terms["unit_minor"], candidate, terms)
    feasible = [
        (unit, sender, signed, terms)
        for sender, (unit, signed, terms) in offers.items()
        if unit <= cap
    ]
    if not feasible:
        raise NoAffordablePlan("No supplier quote fits every participating buyer's price cap.")
    _, _, winner, terms = min(feasible, key=lambda offer: offer[:2])
    # A higher price cannot increase any household's remaining budget.
    split = _distribution(round_, cohort, winner)
    plans = {}
    if round_.approval_keys:
        from . import consent

        plans = consent.plans(round_, cohort, split, winner)
        for key, share in split.items():
            share["allocation_id"] = plans[key]["plan_id"]
    return [
        _sign(
            round_,
            coordinator,
            (round_.coordinator,),
            "proposal",
            _review_payload(
                message_id(message),
                cohort[message["sender"]],
                request_message,
                winner,
                terms,
                pool=split.get(message["sender"]),
                plan=plans.get(message["sender"]),
            ),
            message["sender"],
        )
        for message in messages
    ]


def review(round_, own_need, proposal):
    """Verify the signed supplier terms against this buyer's original limits."""
    terms = _need(_read(round_, own_need, "need", round_.buyers, round_.coordinator))
    buyer = own_need["sender"]
    private = isinstance(proposal, dict) and proposal.get("kind") == "private-proposal"
    if private:
        payload = _read(round_, proposal, "private-proposal", (buyer,), buyer)
        rule = payload.pop("fee_rule", None)
        comparison = _integer(
            payload.pop("comparison_minor", None), 2, _MAX_UNIT_MINOR, "public benchmark"
        )
    else:
        payload = _read(round_, proposal, "proposal", (round_.coordinator,), buyer)
        comparison = rule = None
    _shape(
        payload,
        "need_id",
        "quantity",
        "unit_minor",
        "total_minor",
        "savings_minor",
        "request",
        "quote",
        *(("pool",) if round_.pool else ()),
        *(("plan",) if round_.approval_keys else ()),
    )
    signed_request, signed_quote = payload["request"], payload["quote"]
    quote_payload = _quote(round_, signed_request, signed_quote)
    if quote_payload["quantity"] < terms["quantity"]:
        raise ValueError("The supplier quotes fewer units than this buyer requested.")
    split = None
    if round_.pool:
        local = _shape(
            payload["pool"],
            "expense_minor",
            "shortfall_units",
            "share_minor",
            "minimum_units",
            "minimum_saving_minor",
            "allocation_id",
        )
        split = _share(
            round_.pool,
            terms,
            quote_payload["unit_minor"],
            local["share_minor"],
            local["allocation_id"],
        )
    if private:
        from .private_share import share

        charge = share(
            round_,
            buyer,
            terms["quantity"],
            quote_payload["quantity"],
            quote_payload["unit_minor"],
            comparison,
            rule=rule,
        )
        if split and split["share_minor"] != charge:
            raise ValueError("The private expense share differs from the agreed benchmark.")
    if round_.approval_keys:
        from . import consent

        consent.review(
            round_,
            buyer,
            terms,
            split,
            signed_quote,
            payload["plan"],
            private_policy=[comparison, rule] if private else None,
        )
    expected = _review_payload(
        message_id(own_need),
        terms,
        signed_request,
        signed_quote,
        quote_payload,
        pool=split,
        plan=payload.get("plan"),
    )
    if _canonical(payload) != _canonical(expected):
        raise ValueError("The proposal does not reflect this buyer's need and supplier quote.")
    return {
        "proposal_id": message_id(proposal),
        "supplier": signed_quote["sender"],
        "quantity": payload["quantity"],
        "unit_minor": payload["unit_minor"],
        "total_minor": payload["total_minor"],
        "savings_minor": payload["savings_minor"],
        **({"pool": split} if split else {}),
        **({"comparison_minor": comparison, "fee_rule": rule} if private else {}),
        **({"plan_id": payload["plan"]["plan_id"]} if round_.approval_keys else {}),
        **round_.terms,
    }


def _approval(round_, proposal):
    payload = {"proposal_id": message_id(proposal)}
    if round_.approval_keys:
        from . import consent

        payload.update(consent.approval_fields(proposal))
    return payload


def approve(
    round_,
    owner,
    own_need,
    proposal,
    *,
    confirm,
    now=None,
    extra_pickup_minor=0,
    minimum_gain_minor=1,
):
    """Recheck the owner's private costs locally before signing the reviewed proposal."""
    round_.require_open(now)
    detail = review(round_, own_need, proposal)
    if owner.public_key != own_need["sender"] or confirm != detail["proposal_id"]:
        raise ValueError("Approve the exact reviewed proposal with this buyer's identity.")
    _integer(extra_pickup_minor, 0, _MAX_UNIT_MINOR * _MAX_UNITS, "private pickup expense")
    _integer(minimum_gain_minor, 1, _MAX_UNIT_MINOR * _MAX_UNITS, "minimum gain")
    if extra_pickup_minor and round_.pickup is None:
        raise ValueError("Private pickup expenses require a pickup round.")
    available = detail["pool"]["minimum_saving_minor"] if round_.pool else detail["savings_minor"]
    if available - extra_pickup_minor < minimum_gain_minor:
        raise NoAffordablePlan(
            "The proposed saving after private expenses is below your minimum."
        )
    return _sign(
        round_, owner, round_.buyers, "approval", _approval(round_, proposal), round_.coordinator
    )


def withdraw(round_, owner, own_need, *, now=None):
    round_.require_open(now)
    _need(_read(round_, own_need, "need", round_.buyers, round_.coordinator))
    if owner.public_key != own_need["sender"]:
        raise ValueError("Only the buyer who signed this need can withdraw it.")
    return _sign(
        round_,
        owner,
        round_.buyers,
        "withdrawal",
        {"need_id": message_id(own_need)},
        round_.coordinator,
    )


def finalize(round_, coordinator, needs, proposals, decisions, *, now=None):
    """Attest that every buyer accepted the same aggregate quote."""
    round_.require_open(now)
    supplier, payload = _accepted(round_, needs, proposals, decisions)
    return _sign(round_, coordinator, (round_.coordinator,), "reservation", payload, supplier)


def _accepted(round_, needs, proposals, decisions):
    """Derive the single approvable reservation from all signed decisions."""
    messages = list(needs)
    buyers = _needs(round_, messages)
    by_sender = {}
    for proposal in proposals:
        if proposal.get("kind") == "private-proposal":
            raise ValueError("Private proposals must stay with the household.")
        recipient = proposal.get("recipient")
        if recipient not in buyers or recipient in by_sender:
            raise ValueError("Supply one proposal for each participating buyer.")
        by_sender[recipient] = proposal
    approvals = {}
    for decision in decisions:
        kind = decision.get("kind")
        if kind == "withdrawal":
            withdrawal = _read(round_, decision, "withdrawal", tuple(buyers), round_.coordinator)
            _shape(withdrawal, "need_id")
            if any(
                message["sender"] == decision["sender"]
                and message_id(message) == withdrawal["need_id"]
                for message in messages
            ):
                raise ValueError("A buyer withdrew. Request a new quote for the remaining group.")
            raise ValueError("The withdrawal does not identify a participating need.")
        payload = _read(round_, decision, "approval", tuple(buyers), round_.coordinator)
        _shape(payload, "proposal_id", *(("plan_id", "offer_id") if round_.approval_keys else ()))
        if decision["sender"] in approvals:
            raise ValueError("Supply one approval per participating buyer.")
        approvals[decision["sender"]] = decision
    if set(by_sender) != set(buyers) or set(approvals) != set(buyers):
        raise ValueError("Every participating buyer must approve before a reservation request.")
    agreements = set()
    for message in messages:
        buyer = message["sender"]
        review(round_, message, by_sender[buyer])
        if _approval(round_, by_sender[buyer]) != approvals[buyer]["payload"]:
            raise ValueError("A buyer approved a different proposal.")
        content = by_sender[buyer]["payload"]
        agreements.add((message_id(content["request"]), message_id(content["quote"])))
    if len(agreements) != 1:
        raise ValueError("All buyers must approve the same supplier quote.")
    if _request(round_, content["request"]) != _aggregate(round_, buyers):
        raise ValueError("The approvals do not match the requested group quantity.")
    _check_distribution(round_, buyers, by_sender)
    request_id, quote_id = agreements.pop()
    supplier = content["quote"]["sender"]
    payload = {
        **_aggregate(round_, buyers),
        "request_id": request_id,
        "quote_id": quote_id,
        "unit_minor": content["unit_minor"],
    }
    if round_.approval_keys:
        from . import consent

        payload["consent"] = consent.certificate(round_, approvals)
    return supplier, payload
