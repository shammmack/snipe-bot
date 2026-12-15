import logging

from bot.__main__ import discord_startup_check
from bot.alerts import DM, Alerter
from bot.config import Category
from bot.db import Store


class FakeDiscord:
    def __init__(self, works=True):
        self.works, self.sent, self.checked = works, [], 0

    def send(self, dm, payload, file=None):
        if self.works:
            self.sent.append((dm, payload.get("content") or payload["embeds"][0]["title"]))
        return self.works

    def channel(self, dm):
        self.checked += 1
        return "123" if self.works else None


def setup(tmp_path, works=True):
    cats = {"pc": Category("pc", "PC Parts", 1, "DISCORD_BOT_TOKEN_PC", (), None)}
    dms = {"pc": DM("tok", "42")}
    fake = FakeDiscord(works)
    return Store(str(tmp_path / "b.db")), Alerter(cats, dms, None, discord=fake), cats, dms, fake


def test_says_hello_once_then_only_checks(tmp_path, caplog):
    store, alerter, cats, dms, fake = setup(tmp_path)
    log = logging.getLogger("t")
    with caplog.at_level(logging.INFO):
        discord_startup_check(store, alerter, cats, dms, None, log)
        discord_startup_check(store, alerter, cats, dms, None, log)
    assert len(fake.sent) == 2 and "online" in fake.sent[0][1]  # hello, then a sample deal
    assert "TEST" in fake.sent[1][1]
    assert fake.checked == 1
    assert "Discord: OK" in caplog.text


def test_reports_not_working(tmp_path, caplog):
    store, alerter, cats, dms, fake = setup(tmp_path, works=False)
    with caplog.at_level(logging.INFO):
        discord_startup_check(store, alerter, cats, dms, None, logging.getLogger("t"))
    assert "NOT WORKING" in caplog.text
