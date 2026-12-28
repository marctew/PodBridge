"""Menus are Design Uniformity's (DESIGN-SPEC 7.8): its confirm.js opens, places and closes them."""
import re
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "podbridge"
TEMPLATES = APP / "templates"
PAGES = {str(p.relative_to(TEMPLATES)): p.read_text(encoding="utf-8") for p in TEMPLATES.rglob("*.html") if p.parent.name != "macros"}


def test_every_menu_is_the_designs():
    menus = [tag for page in PAGES.values() for tag in re.findall(r'<details class="menu-wrap[^>]*>', page)]
    assert menus and all("data-du-menu" in tag for tag in menus), menus


def test_confirm_js_is_on_every_page_once_and_does_menus():
    assert [name for name, page in PAGES.items() if "design/confirm.js'" in page] == ["base.html"]
    assert "data-du-menu" in (APP / "static/design/confirm.js").read_text(encoding="utf-8")
