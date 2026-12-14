"""Use real encrypted outcomes and loopback TLS without opening the practice window."""

import asyncio
from threading import current_thread, main_thread

import pytest

from humanai_coordination import count_client, count_practice, count_window, outcomes
from humanai_coordination.cli import _configuration
from humanai_coordination.messages import Identity
from humanai_coordination.transport import Endpoint

pytest.importorskip("aitwin")
from aitwin.vault import Vault


@pytest.mark.parametrize("discrepancy", [False, True])
def test_practice_requires_separate_live_owner_decisions(monkeypatch, discrepancy):
    observed = []
    save = count_practice._save_outcome

    def observe(agent, vault, owner, received):
        assert current_thread() is not main_thread()
        uid = save(agent, vault, owner, received)
        report = outcomes.read(vault.get(uid))
        _, check = count_client._selected(vault, uid, owner)
        assert check.bounds()["compatible_with_total"]
        assert report["handoff"]["collected"] == 66
        assert report["quoted_unit_minor"] == 27
        observed.append((report["reserved"], report["received"]))
        return uid

    def window(args):
        assert current_thread() is main_thread() and args.practice
        assert observed == [(24, 24), (18, 17 if discrepancy else 18), (30, 24)]
        assert not args.session.exists()
        owner = Identity.load(args.key)
        route = Endpoint.from_dict(_configuration(args.route), args.route.parent)
        assert route.host == "127.0.0.1" and route.certificate.is_file()
        with Vault.open(args.vault, args.practice_passphrase) as vault:

            def run(action, confirm=None):
                return asyncio.run(
                    count_client.check_group(
                        vault, args.id, owner, route, args.session, action=action, confirm=confirm
                    )
                )

            with pytest.raises(ValueError, match="Cancelled"):
                run("enroll", lambda _: False)
            assert not args.session.exists()
            enrolled, _ = run("enroll", lambda _: True)
            assert enrolled["status"] == "ready"
            assert enrolled["members"] == enrolled["enrolled"] == 3
            assert enrolled["submitted"] == 2
            assert enrolled["submission_id"] is None
            with pytest.raises(ValueError, match="Cancelled"):
                run("submit", lambda _: False)
            assert run("status")[0] == enrolled
            result, proof = run("submit", lambda _: True)
            assert result["status"] == ("discrepancy" if discrepancy else "matched")
            assert result["submitted"] == 3
            assert run("status")[0] == result
            assert count_client.verify_saved(vault, args.id, owner, args.session, proof) == result
        folders.append(args.vault.parent)
        return 0

    folders = []
    monkeypatch.setattr(count_practice, "_save_outcome", observe)
    monkeypatch.setattr(count_window, "launch", window)
    assert count_practice.launch(discrepancy) == 0
    assert len(folders) == 1 and not folders[0].exists()


def test_cancelling_before_enrollment_releases_private_files(monkeypatch):
    folders = []

    def close(args):
        assert not args.session.exists()
        folders.append(args.vault.parent)
        raise KeyboardInterrupt

    monkeypatch.setattr(count_window, "launch", close)
    with pytest.raises(KeyboardInterrupt):
        count_practice.launch()
    assert len(folders) == 1 and not folders[0].exists()


def test_setup_failure_propagates_before_launch_and_cleans_up(monkeypatch):
    folders = []

    def fail(folder, owners):
        folders.append(folder)
        raise OSError("Practice setup failed")

    monkeypatch.setattr(count_practice, "_booking", fail)
    monkeypatch.setattr(count_window, "launch", lambda _: pytest.fail("Unexpected window"))
    with pytest.raises(OSError, match="Practice setup failed"):
        count_practice.launch()
    assert len(folders) == 1 and not folders[0].exists()
