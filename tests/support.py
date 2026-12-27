"""Shared helpers for the Ho-Ho-Hold unit tests."""

from __future__ import annotations

import copy
import json
import pathlib

from hohohold.box import BoxClient
from hohohold.clause import Clause
from hohohold.gateway import ConnectorDescriptor, GatewayClient
from hohohold.mockgateway import ConnectorPolicy, LocalGateway

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
EXAMPLES = REPO_ROOT / "examples"
NOW = "2026-12-27T08:00:00+09:00"


def fixture_account() -> dict:
    return json.loads((EXAMPLES / "fixtures" / "box_account.json").read_text(encoding="utf-8"))


def fixture_text(file_id: str) -> str:
    for file in fixture_account()["files"]:
        if file["id"] == file_id:
            return file["content"]
    raise KeyError(file_id)


def fixture_name(file_id: str) -> str:
    for file in fixture_account()["files"]:
        if file["id"] == file_id:
            return file["name"]
    raise KeyError(file_id)


def inbox_file_refs() -> list[dict]:
    return [{"id": f["id"], "name": f["name"]} for f in fixture_account()["files"]]


def load_clause() -> Clause:
    return Clause.load(EXAMPLES / "clause.json")


def load_descriptor() -> ConnectorDescriptor:
    return ConnectorDescriptor.from_dict(json.loads((EXAMPLES / "connector_box.json").read_text(encoding="utf-8")))


def make_world(account: dict | None = None, policy: ConnectorPolicy | None = None,
               sprite: str = "hohohold", labels: tuple[str, ...] = ("hohohold",),
               page_size: int | None = None):
    descriptor = load_descriptor()
    local = LocalGateway(account if account is not None else fixture_account(),
                         provider=descriptor.provider, connection_id=descriptor.connection_id,
                         policy=policy or ConnectorPolicy(name_prefix="hoho"), page_size=page_size)
    client = GatewayClient(descriptor, transport=local.transport(sprite, labels), allow_offline=True)
    return local, client, BoxClient(client)


def copy_account() -> dict:
    return copy.deepcopy(fixture_account())
