"""The back-office pages of the Manager view ask only for what the server has, and never open an item by themselves."""

from __future__ import annotations

import re
from pathlib import Path

from app.services import manager_items
from app.services.dashboard_summary import MANAGER_PERIODS

PORTAL = Path(__file__).resolve().parents[1] / "portal"
CONSOLE = PORTAL / "app" / "admin" / "(console)"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_every_list_a_page_links_to_exists():
    pages = read(PORTAL / "components/admin/ManagerHome.tsx") + read(CONSOLE / "trends/page.tsx")
    asked = set(re.findall(r'\blist(?:Of)?\("([a-z_]+)"', pages))
    assert len(asked) > 12 and asked <= set(manager_items.KINDS), asked - set(manager_items.KINDS)
    # A list of how things stand now is not given a period it would ignore.
    assert not set(re.findall(r'\blist\("([a-z_]+)"', pages)) & manager_items.AS_OF_NOW


def test_every_help_text_a_page_names_exists():
    """What each number counts: the back office lists it, the desktop shows it on the number."""
    home, trends = read(PORTAL / "components/admin/ManagerHome.tsx"), read(CONSOLE / "trends/page.tsx")
    asked = set(re.findall(r'\["[^"]+", "([a-z_]+)"\]', home.split("const COUNTED")[1].split("];")[0] + trends.split("<Counts")[1]))
    assert len(asked) > 35 and asked <= set(manager_items.HELP), asked - set(manager_items.HELP)


def test_the_periods_are_the_same():
    block = re.search(r"export const PERIODS = \{(.+?)\}", read(PORTAL / "lib/manager.ts")).group(1)
    assert set(re.findall(r'"?(\w+)"?: "', block)) == set(MANAGER_PERIODS)


def test_an_item_is_only_opened_by_a_click():
    """Next.js can fetch a <Link> before anybody clicks, and each look at a plate is written down."""
    page = read(CONSOLE / "details/page.tsx")
    assert page.count("${PATH}/${kind}/") == 1 and "<a href={`${PATH}/${kind}/" in page
    for other in [*PORTAL.glob("components/admin/*.tsx"), CONSOLE / "trends/page.tsx"]:
        assert "details/" not in read(other).replace("/admin/details\"", ""), other.name
