"""Keep the two synthetic pickup offers on a consistent inventory clock."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from humanai_coordination import household, market
from humanai_coordination.messages import Identity


@pytest.mark.parametrize("alternative", [False, True])
def test_rehearsal_signs_both_offers_across_utc_midnight(tmp_path, monkeypatch, alternative):
    pytest.importorskip("aitwin")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_pickup as fixture

    start = datetime(2026, 12, 14, 23, 59, 50, tzinfo=UTC)
    stamp = int(start.timestamp())

    class NextDay(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(stamp + 12, tz)

    # The round remains open. A real forecast reviewed yesterday must expire.
    monkeypatch.setattr(household, "datetime", NextDay)
    monkeypatch.setattr(market, "time", lambda: stamp + 12)
    owner = Identity.generate()
    owner.save(tmp_path / "identity.key")
    role = market.Round(
        **fixture._ITEM,
        round_id="shared" if alternative else "original",
        expires_at=stamp + 300,
        coordinator=Identity.generate().public_key,
        buyers=(owner.public_key,),
        suppliers=(Identity.generate().public_key,),
        pickup=market.Pickup("market", stamp + 720, stamp + 3600, 1 if alternative else 3),
        pool=market.CostPool(90, 6) if alternative else None,
    )
    fixture._write(
        tmp_path / ("buyer-alternative.json" if alternative else "round.json"), role.to_dict()
    )
    ids = fixture._inventory(tmp_path, 24, start.date())
    result = fixture._sign(tmp_path, 24, stamp, ids, alternative=alternative)
    assert result["payload"]["quantity"] == 24
    assert result["round_id"] == role.round_id
