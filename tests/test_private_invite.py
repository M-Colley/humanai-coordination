"""Signed pickup invitations work offline, require a pinned signer and bind every term."""

import json
from copy import deepcopy

import pytest
from test_private_market import group

from humanai_coordination import private_cli, private_invite, transport
from humanai_coordination.messages import Identity, decode_message


@pytest.fixture
def example(tmp_path):
    d = group()
    d.pem = tmp_path / "tls" / "public.pem"
    d.host = "pickup.example"
    d.fingerprint = transport.certificate(d.pem.parent, d.host)
    d.public = d.pem.read_bytes()
    d.signed = private_invite.issue(d.r, d.hub, 29, d.public, d.host, 8771, 8772)
    d.hub.save(tmp_path / "hub.key")
    d.a.save(tmp_path / "a.key")
    d.raw = next(row for row in d.signed if row["recipient"] == d.a.public_key)
    (tmp_path / "invite.json").write_text(json.dumps(d.raw), encoding="utf8")
    return d


def test_one_invitation_per_participant(example):
    d = example
    assert len(d.signed) == 5
    assert {s["recipient"] for s in d.signed} == set(d.r.approval_keys + d.r.suppliers)
    common = set()
    for item in d.signed:
        key = item["recipient"]
        invite = private_invite.inspect(item, d.r.coordinator, key)
        review = invite.review()
        assert review["certificate_sha256"] == d.fingerprint
        assert review["round"]["approval_keys"] == list(d.r.approval_keys)
        common.add(review["public_agreement"])
        assert invite.endpoint.host == d.host
        if key in d.r.approval_keys:
            assert invite.role.buyers == (key,) and invite.role.pool == d.r.pool
            assert invite.comparison == 29 and invite.endpoint.port == 8771
        else:
            assert (
                invite.role == d.store
                and invite.comparison is None
                and invite.endpoint.port == 8772
            )
            assert (
                "pool" not in item["payload"]["role"]
                and "comparison_minor" not in item["payload"]
            )
    assert len(common) == 1


@pytest.mark.parametrize(
    "name",
    [
        "endorser",
        "recipient",
        "certificate",
        "group",
        "price",
        "round",
        "foreign_terms",
        "host",
        "extra",
        "port",
    ],
)
def test_fail_closed_on_inconsistent_or_modified_invitations(example, name):
    d = example
    msg = deepcopy(d.raw)
    sender = d.r.coordinator
    target = d.a.public_key
    fields = msg["payload"]
    if name == "endorser":
        sender = Identity.generate().public_key
    elif name == "recipient":
        target = d.b.public_key
    elif name == "price":
        fields["comparison_minor"] += 1
    else:
        if name == "certificate":
            fields["certificate"] = "../public.pem"
        elif name == "group":
            fields["role"]["buyers"] = list(d.r.buyers)
        elif name == "round":
            fields["role"]["round_id"] = "earlier"
        elif name == "foreign_terms":
            fields["role"]["coordinator"] = Identity.generate().public_key
        elif name == "host":
            fields["host"] = "elsewhere.example"
        elif name == "extra":
            fields["destination"] = "unused"
        elif name == "port":
            fields["port"] = True
        msg = d.hub.sign("private-invite", d.r.round_id, fields, target)
    with pytest.raises(ValueError):
        private_invite.inspect(msg, sender, target)


def test_never_copy_private_credentials_or_bundle_certificates(example):
    d = example

    def issue(data):
        return private_invite.issue(d.r, d.hub, 29, data, d.host, 8771, 8772)

    for extra in (d.public, (d.pem.parent / "server.key").read_bytes()):
        with pytest.raises(ValueError):
            issue(d.public + extra)
    assert issue(d.public.replace(b"\n", b"\r\n")) == d.signed


def test_issue_and_inspect_offline_without_overwriting_output(example, tmp_path, capsys):
    d = example
    config = tmp_path / "round.json"
    config.write_text(json.dumps(d.r.to_dict()), encoding="utf8")
    out = tmp_path / "out"
    issue = [
        "issue",
        "--round",
        str(config),
        "--key",
        str(tmp_path / "hub.key"),
        "--certificate",
        str(d.pem),
        "--output",
        str(out),
        "--host",
        d.host,
        "--board-port",
        "8771",
        "--store-port",
        "8772",
        "--comparison-minor",
        "29",
    ]
    assert private_invite.main(issue) == 0
    receipts = json.loads(capsys.readouterr().out)
    assert receipts["files"] == 5
    assert private_invite.main(issue) == 1
    filename = out / (d.a.public_key + ".json")
    assert decode_message(filename.read_bytes()) == d.raw
    assert (
        private_invite.main(
            [
                "inspect",
                "--invite",
                str(filename),
                "--coordinator",
                d.r.coordinator,
                "--key",
                str(tmp_path / "a.key"),
            ]
        )
        == 0
    )
    checked = json.loads(capsys.readouterr().out)
    for field in ("public_agreement", "household_agreement", "comparison_minor"):
        assert receipts[field] == checked[field]


def test_cli_rejects_term_override_and_role_change_before_connecting(example, tmp_path, capsys):
    d = example
    base = ["--key", str(tmp_path / "a.key"), "--invite", str(tmp_path / "invite.json")]
    trusted = ["--coordinator", d.r.coordinator]
    args = ["owner", *base, "--evidence", "unused", "--vault", "unused", "--policy", "unused"]
    for extra in ([], [*trusted, "--round", "different"], [*trusted, "--comparison-minor", "30"]):
        assert private_cli.main([*args, *extra]) == 1
        assert "independently verified" in capsys.readouterr().err
    assert private_cli.main(["supplier", *base, *trusted, "--ledger", "unused"]) == 1
    assert "role" in capsys.readouterr().err
