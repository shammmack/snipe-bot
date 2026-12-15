import base64
import json

import pytest

from bot.config import Item, Settings
from bot.db import Store
from bot.github import GitHubError, GitHubFile
from bot.runner import Bot


class Resp:
    def __init__(self, status, body=None, content=b""):
        self.status_code, self._body = status, body if body is not None else {}
        self.text = json.dumps(self._body)
        self.content = content

    def json(self):
        return self._body


class FakeGitHub:
    """Just enough of GitHub: branches, refs and one file."""
    def __init__(self, branch_exists=False, file=None):
        self.branch_exists, self.file, self.calls = branch_exists, file, []

    def request(self, method, url, headers, timeout, json=None, params=None):
        path = url.split("/repos/me/snipe-bot", 1)[1]
        self.calls.append((method, path))
        if method == "GET" and path == "/branches/product-list":
            return Resp(200 if self.branch_exists else 404)
        if method == "GET" and path == "":
            return Resp(200, {"default_branch": "main"})
        if method == "GET" and path == "/git/ref/heads/main":
            return Resp(200, {"object": {"sha": "abc"}})
        if method == "POST" and path == "/git/refs":
            assert json == {"ref": "refs/heads/product-list", "sha": "abc"}
            self.branch_exists = True
            return Resp(201)
        if method == "GET" and path == "/contents/products.csv":
            if self.file is None:
                return Resp(404)
            if "raw" in headers.get("Accept", ""):
                return Resp(200, content=self.file)
            return Resp(200, {"sha": "f1", "content": base64.b64encode(self.file).decode()})
        if method == "PUT" and path == "/contents/products.csv":
            assert json["branch"] == "product-list"
            self.file = base64.b64decode(json["content"])
            self.last_put = json
            return Resp(201)
        raise AssertionError((method, path))


def gh(fake):
    return GitHubFile("token", "me/snipe-bot", "product-list", "products.csv", session=fake)


def test_creates_branch_then_saves_file():
    fake = FakeGitHub()
    assert gh(fake).write(b"a,b\n", "Product list")
    assert ("POST", "/git/refs") in fake.calls and fake.file == b"a,b\n"
    assert "sha" not in fake.last_put


def test_updates_existing_file_and_skips_identical():
    fake = FakeGitHub(branch_exists=True, file=b"old\n")
    assert gh(fake).write(b"new\n", "Product list")
    assert fake.last_put["sha"] == "f1" and fake.file == b"new\n"
    n = len(fake.calls)
    assert not gh(fake).write(b"new\n", "Product list")   # no change: no commit
    assert ("PUT", "/contents/products.csv") not in fake.calls[n:]


def test_refuses_main_branch():
    with pytest.raises(ValueError):
        GitHubFile("t", "me/snipe-bot", "main", "products.csv")


def test_bad_token_gives_a_clear_error():
    class Denied:
        def request(self, *a, **k):
            return Resp(403, {"message": "Resource not accessible by personal access token"})
    with pytest.raises(GitHubError, match="Contents: Read and write"):
        gh(Denied()).write(b"x", "m")


def test_sync_runs_when_products_are_added_every_15_minutes():
    clock = [1_800_000_000.0]
    syncs = []
    bot = Bot(Settings(), [Item("RTX 3060", "g", "pc", ("3060",))], Store(":memory:"), [], None,
              now=lambda: clock[0], syncer=lambda: syncs.append(clock[0]))
    def add(key):
        bot.store.add_to_catalog(key, "product", "pc", "RTX 3060", key, "used", "t", "u", 100, clock[0])
    add("a")
    bot.maybe_sync()                     # first time: saves
    clock[0] += 60
    add("b")
    bot.maybe_sync()                     # too soon
    clock[0] += 15 * 60
    bot.maybe_sync()                     # 15 min later, something new: saves
    clock[0] += 15 * 60
    bot.maybe_sync()                     # nothing new: skips
    clock[0] += 24 * 3600
    bot.maybe_sync()                     # a day later: saves anyway (fresh counts)
    assert len(syncs) == 3


def test_reads_file_back():
    assert gh(FakeGitHub()).read() is None
    assert gh(FakeGitHub(branch_exists=True, file=b"x,y\n")).read() == b"x,y\n"


def test_product_list_survives_a_restart_with_an_empty_database():
    from bot.products import catalog_csv, catalog_rows_from_csv
    old = Store(":memory:")
    old.add_to_catalog("product|RTX 3060|used", "product", "pc", "RTX 3060", "RTX 3060", "used", "Zotac 3060", "u1", 250, 1765790000)
    old.add_to_catalog("product|RTX 3060|used", "product", "pc", "RTX 3060", "RTX 3060", "used", "MSI 3060", "u2", 270, 1765790000)
    old.add_to_catalog("title|Barbour Jacket|used|bedale · navy", "title", "clothes", "Barbour Jacket", "bedale · navy",
                       "used", "Barbour Bedale navy", "u3", 90, 1765790000)
    saved = catalog_csv(old.catalog_rows(), [])

    new = Store(":memory:")  # the database was lost
    new.add_to_catalog("product|PS5 Pro|used", "product", "consoles", "PS5 Pro", "PS5 Pro", "used", "PS5 Pro", "u4", 700, 1765800000)
    assert new.restore_catalog(catalog_rows_from_csv(saved)) == 2
    rows = {r["key"]: r for r in new.catalog_rows()}
    assert set(rows) == {"product|RTX 3060|used", "title|Barbour Jacket|used|bedale · navy", "product|PS5 Pro|used"}
    assert rows["product|RTX 3060|used"]["count"] == 2 and rows["product|RTX 3060|used"]["total"] == 520
    # restoring again adds nothing, and a new sighting still adds up
    assert new.restore_catalog(catalog_rows_from_csv(saved)) == 0
    new.add_to_catalog("product|RTX 3060|used", "product", "pc", "RTX 3060", "RTX 3060", "used", "x", "u5", 230, 1765900000)
    assert {r["key"]: r for r in new.catalog_rows()}["product|RTX 3060|used"]["count"] == 3
