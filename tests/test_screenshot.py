"""
Tests for Playwright screenshot capture helpers: accordion expansion, full-height
blade viewport resizing, and Properties blade activation.
Licensed under GNU AGPLv3.
"""

from unittest.mock import MagicMock, patch
from intune_visual_doc.visual.screenshot import ScreenshotManager, build_blade_urls


class _FakeLocator:
    def __init__(self, items):
        self._items = items

    def count(self):
        return len(self._items)

    @property
    def first(self):
        return _FakeElement(self._items[0]) if self._items else _FakeElement(None)

    def nth(self, idx):
        return _FakeElement(self._items[idx]) if 0 <= idx < len(self._items) else _FakeElement(None)


class _FakeElement:
    def __init__(self, item):
        self._item = item

    def count(self):
        return 1 if self._item is not None else 0

    def is_visible(self):
        return bool(self._item and self._item.get("visible", True))

    def scroll_into_view_if_needed(self, timeout=2000):
        if self._item is not None:
            self._item["scrolled"] = True

    def click(self, timeout=3000):
        if self._item is not None:
            self._item["clicked"] = True
            self._item["expanded"] = True
            cb = self._item.get("on_click")
            if cb:
                cb()

    def evaluate(self, expr):
        if self._item is not None:
            self._item["evaluated"] = expr


class _FakeFrame:
    def __init__(self, state):
        self._state = state
        self.evaluated_scripts = []

    def locator(self, selector):
        items = self._state.get(selector, [])
        if callable(items):
            items = items()
        return _FakeLocator(items)

    def evaluate(self, script, *args):
        self.evaluated_scripts.append((script, args))
        handler = self._state.get("__evaluate__")
        if callable(handler):
            return handler(script, *args)
        return 0


def test_build_blade_urls_apps_uses_properties_index_2():
    """Verify Mobile Apps properties route targets SettingsMenu/~/2."""
    urls = build_blade_urls({"id": "app-123", "name": "M365 Apps", "category": "apps"})
    assert urls["overview"].endswith("/SettingsMenu/~/0/appId/app-123")
    assert urls["properties"].endswith("/SettingsMenu/~/2/appId/app-123")


def test_expand_all_accordions_handles_nested_rounds_and_ignores_chrome():
    """Verify multi-round expansion opens parent and newly revealed child accordions."""
    child = {"name": "BitLocker Child", "expanded": False, "visible": True}
    accordions = []

    def reveal_child():
        if child not in accordions:
            accordions.append(child)

    parent_a = {"name": "Administrative Templates", "expanded": False, "visible": True, "on_click": reveal_child}
    parent_b = {"name": "BitLocker", "expanded": False, "visible": True}
    accordions.extend([parent_a, parent_b])

    # Unrelated Azure chrome button must NOT be in ACCORDION_SELECTORS
    chrome_btn = {"name": "Account menu", "expanded": False, "visible": True}

    frame = _FakeFrame({
        '.fxc-accordion-header[aria-expanded="false"]': lambda: [a for a in accordions if not a["expanded"]],
        'button.fxs-menu-account[aria-expanded="false"]': [chrome_btn],
    })
    page = MagicMock()
    page.frames = [frame]

    with patch("intune_visual_doc.visual.screenshot.time.sleep"):
        expanded = ScreenshotManager._expand_all_accordions(page)

    assert expanded == 3
    assert parent_a["expanded"] is True
    assert parent_b["expanded"] is True
    assert child["expanded"] is True
    assert chrome_btn["expanded"] is False


def test_expand_viewport_to_fit_blade_grows_and_resets_scroll():
    """Verify viewport grows to fit blade scroll overflow and resets scrollTop."""
    overflows = iter([1350, 0])

    def fake_eval(script, *args):
        if "maxOverflow" in script:
            return next(overflows, 0)
        return None

    frame = _FakeFrame({"__evaluate__": fake_eval})
    page = MagicMock()
    page.frames = [frame]
    page.main_frame = frame

    with patch("intune_visual_doc.visual.screenshot.time.sleep"):
        final_h = ScreenshotManager._expand_viewport_to_fit_blade(page, base_width=1440, base_height=900)

    assert final_h == 900 + 1350 + 140
    page.set_viewport_size.assert_called_once_with({"width": 1440, "height": 2390})
    assert any("scrollTop = 0" in s for s, _ in frame.evaluated_scripts)


def test_expand_viewport_to_fit_blade_caps_at_max_height():
    """Verify extreme policy blades clamp at MAX_VIEWPORT_HEIGHT and focus settings."""
    cfg_heading = {"name": "Configuration settings", "visible": True}

    def fake_eval(script, *args):
        if "maxOverflow" in script:
            return 25000
        return None

    frame = _FakeFrame({
        "__evaluate__": fake_eval,
        'text="Configuration settings"': [cfg_heading],
    })
    page = MagicMock()
    page.frames = [frame]
    page.main_frame = frame

    with patch("intune_visual_doc.visual.screenshot.time.sleep"):
        final_h = ScreenshotManager._expand_viewport_to_fit_blade(
            page,
            base_width=1440,
            base_height=900,
            max_height=12000,
        )

    assert final_h == 12000
    page.set_viewport_size.assert_called_with({"width": 1440, "height": 12000})
    assert "scrollIntoView" in cfg_heading.get("evaluated", "")


def test_activate_properties_view_clicks_apps_sidebar_menu_item():
    """Verify Apps blade clicks 'a.fxc-menu-item:has-text(\"Properties\")' in-place."""
    prop_link = {"name": "Properties", "visible": True}
    frame = _FakeFrame({'a.fxc-menu-item:has-text("Properties")': [prop_link]})
    page = MagicMock()
    page.url = "https://intune.microsoft.com/#view/Microsoft_Intune_Apps/SettingsMenu/~/0/appId/abc"
    page.frames = [frame]

    with patch("intune_visual_doc.visual.screenshot.time.sleep"):
        clicked = ScreenshotManager._activate_properties_view(page)

    assert clicked is True
    assert prop_link.get("clicked") is True


def test_activate_properties_view_skips_tabs_on_policy_summary_blade():
    """Verify PolicySummaryBlade scrolls Configuration settings instead of clicking nav tabs."""
    cfg_heading = {"name": "Configuration settings", "visible": True}
    tab_btn = {"name": "Properties", "visible": True}
    frame = _FakeFrame({
        '[role="tab"]:has-text("Properties")': [tab_btn],
        'text="Configuration settings"': [cfg_heading],
    })
    page = MagicMock()
    page.url = "https://intune.microsoft.com/#view/Microsoft_Intune_Workflows/PolicySummaryBlade/policyId/abc"
    page.frames = [frame]

    with patch("intune_visual_doc.visual.screenshot.time.sleep"):
        clicked = ScreenshotManager._activate_properties_view(page)

    assert clicked is False
    assert not tab_btn.get("clicked")
    assert "scrollIntoView" in cfg_heading.get("evaluated", "")
