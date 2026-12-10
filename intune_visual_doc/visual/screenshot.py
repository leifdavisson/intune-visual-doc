"""
Playwright screenshot capture engine for Microsoft Intune Admin Center.
Captures Overview dashboards and Properties blades for documented policies.
"""

import os
import time
from urllib.parse import quote
from typing import Dict, Any, List, Optional
from playwright.sync_api import sync_playwright, Page

from ..auth.portal_auth import ensure_portal_session
from ..generator.engine import slugify
from ..prerequisites import AUTH_DIR, load_config


def build_blade_urls(policy: Dict[str, Any]) -> Dict[str, str]:
    """Build modern Ibiza / ReactView deep-link URLs to Intune Admin Center blades."""
    p_id = policy.get("id") or ""
    p_name = policy.get("name") or ""
    encoded_name = quote(p_name, safe="")
    category = policy.get("category", "")
    cat_label = policy.get("category_label", "")
    raw = policy.get("raw") or {}
    odata_type = str(raw.get("@odata.type") or "")
    is_assigned = "true" if policy.get("assignments") else "false"

    dev_base = "https://intune.microsoft.com/#view/Microsoft_Intune_DeviceSettings"
    wf_base = "https://intune.microsoft.com/#view/Microsoft_Intune_Workflows"
    app_base = "https://intune.microsoft.com/#view/Microsoft_Intune_Apps"

    if category == "compliance" or "CompliancePolicy" in odata_type:
        overview = (
            f"{dev_base}/CompliancePolicyOverview.ReactView/policyId/{p_id}"
            f"/policyName/{encoded_name}/platform~/8/policyType~/35/policyJourneyState~/1"
        )
        return {"overview": overview, "properties": overview}

    if category == "apps" or cat_label == "Mobile Application":
        return {
            "overview": f"{app_base}/SettingsMenu/~/0/appId/{p_id}",
            "properties": f"{app_base}/SettingsMenu/~/2/appId/{p_id}",
        }

    if category == "scripts" or cat_label == "Device Script":
        return {
            "overview": f"{dev_base}/PowershellScriptMenuBlade/~/overview/policyId/{p_id}",
            "properties": f"{dev_base}/PowershellScriptMenuBlade/~/properties/policyId/{p_id}",
        }

    if category == "enrollment" or cat_label == "Enrollment Configuration":
        url = f"{dev_base}/DevicesMenu/~/enrollment"
        return {"overview": url, "properties": url}

    # Settings Catalog & Unified Endpoint Security Policies (configurationPolicies)
    if (
        raw.get("technologies")
        or category == "endpoint_security"
        or cat_label in ("Settings Catalog", "Endpoint Security")
    ):
        tech = raw.get("technologies") or "mdm"
        t_ref = raw.get("templateReference") or {}
        tmpl_id = t_ref.get("templateId") or ""
        platform = raw.get("platforms") or "windows10"
        url = (
            f"{wf_base}/PolicySummaryBlade/policyId/{p_id}"
            f"/isAssigned~/{is_assigned}/technology/{tech}"
            f"/templateId/{tmpl_id}/platformName/{platform}"
        )
        return {"overview": url, "properties": url}

    # Legacy Device Configuration Templates (deviceConfigurations)
    url = (
        f"{dev_base}/PolicySummaryReportBlade/policyId/{p_id}"
        f"/policyName/{encoded_name}/policyJourneyState~/0"
        f"/policyType~/74/isAssigned~/{is_assigned}"
    )
    return {"overview": url, "properties": url}


class ScreenshotManager:
    DEFAULT_VIEWPORT_WIDTH = 1440
    DEFAULT_VIEWPORT_HEIGHT = 900
    MAX_VIEWPORT_HEIGHT = 12000

    # Strict allowlist of settings accordion / collapsible group selectors.
    # Never match Azure shell chrome (topbar menus, account menu, blade veils, or info balloons).
    ACCORDION_SELECTORS = (
        '.fxc-accordion-header[aria-expanded="false"]',
        '.ms-Accordion-header[aria-expanded="false"]',
        'button.ms-GroupHeader-expand[aria-expanded="false"]',
        '[data-automationid="GroupedList"] button[aria-expanded="false"]',
        '[role="treeitem"][aria-expanded="false"] > button',
    )

    # Selectors that switch an open blade from Overview/Monitor into its Properties view.
    PROPERTIES_NAV_SELECTORS = (
        'a.fxc-menu-item:has-text("Properties")',
        '[role="tab"]:has-text("Properties")',
        'button[role="tab"]:has-text("Properties")',
        '.fxs-blade-navigation-item:has-text("Properties")',
        'a:has-text("Properties")',
    )

    # Signals that an Intune blade or ReactView iframe has finished initial content render.
    BLADE_READY_SELECTORS = (
        '.fxc-accordion-header',
        'text="Configuration settings"',
        '[role="tab"]:has-text("Properties")',
        'a.fxc-menu-item:has-text("Properties")',
        'text="App information"',
        'text="Compliance settings"',
        'text="Enrollment options"',
    )

    def __init__(self, output_dir: str = "docs", headless: bool = True):
        self.output_dir = os.path.abspath(output_dir)
        self.assets_dir = os.path.join(self.output_dir, "assets", "screenshots")
        self.headless = headless
        os.makedirs(self.assets_dir, exist_ok=True)

    @staticmethod
    def _is_login_or_error_page(page: Page) -> bool:
        """Detect if Playwright landed on an Entra login redirect or Ibiza 404 blade."""
        try:
            url = (page.url or "").lower()
            title = (page.title() or "").lower()
            if "login.microsoftonline.com" in url or "/kmsi" in url:
                return True
            if "sign in" in title or title.startswith("error -"):
                return True
        except Exception:
            return True
        return False

    @classmethod
    def _wait_for_blade_render(cls, page: Page, timeout_sec: float = 10.0) -> None:
        """Wait for Ibiza blades, ReactView iframes, and settings sections to finish rendering."""
        deadline = time.time() + timeout_sec
        ready = False
        while time.time() < deadline:
            if cls._is_login_or_error_page(page):
                return
            try:
                for frame in reversed(page.frames):
                    for selector in cls.BLADE_READY_SELECTORS:
                        try:
                            if frame.locator(selector).first.count() > 0:
                                ready = True
                                break
                        except Exception:
                            continue
                    if ready:
                        break
            except Exception:
                pass
            if ready:
                break
            time.sleep(0.4)
        time.sleep(1.8 if ready else 2.5)

    @classmethod
    def _activate_properties_view(cls, page: Page) -> bool:
        """
        Switch an open blade to its Properties view when a Properties tab or sidebar item exists.
        Returns True if a Properties navigation item was clicked.
        """
        current_url = page.url or ""

        # On blades with a dedicated Properties tab or left-menu item (Compliance, Apps, Scripts), click it.
        if "PolicySummaryBlade" not in current_url and "PolicySummaryReportBlade" not in current_url:
            for frame in reversed(page.frames):
                for selector in cls.PROPERTIES_NAV_SELECTORS:
                    try:
                        loc = frame.locator(selector).first
                        if loc.count() > 0 and loc.is_visible():
                            loc.click(timeout=3000)
                            time.sleep(2.5)
                            return True
                    except Exception:
                        continue

        # On unified summary blades, scroll Configuration settings into view to trigger any lazy render.
        for frame in reversed(page.frames):
            try:
                loc = frame.locator('text="Configuration settings"').first
                if loc.count() > 0:
                    loc.evaluate("el => el.scrollIntoView({block: 'start', behavior: 'instant'})")
                    time.sleep(0.8)
                    break
            except Exception:
                continue
        return False

    @classmethod
    def _expand_all_accordions(
        cls,
        page: Page,
        max_rounds: int = 5,
        max_clicks: int = 80,
    ) -> int:
        """
        Expand all collapsed settings accordions and grouped sections across all frames.
        Runs multiple rounds so nested child accordions revealed after parent expansion also open.
        Returns total number of accordion/group items expanded.
        """
        total_expanded = 0

        # 1. Click an explicit 'Expand all' button if the blade renders one.
        for frame in page.frames:
            try:
                expand_all = frame.locator('button:has-text("Expand all")').first
                if expand_all.count() > 0 and expand_all.is_visible():
                    expand_all.click(timeout=3000)
                    total_expanded += 1
                    time.sleep(0.8)
            except Exception:
                continue

        # 2. Iteratively expand collapsed accordion headers until none remain (or cap reached).
        for _ in range(max_rounds):
            if total_expanded >= max_clicks:
                break
            expanded_this_round = 0

            for frame in page.frames:
                for selector in cls.ACCORDION_SELECTORS:
                    try:
                        count = frame.locator(selector).count()
                    except Exception:
                        continue
                    if count <= 0:
                        continue

                    # Track remaining budget and click each currently collapsed header safely.
                    for idx in range(count):
                        if total_expanded >= max_clicks:
                            break
                        try:
                            # Always query the first still-collapsed item; fall back to idx if state didn't flip.
                            loc = frame.locator(selector).first
                            if loc.count() == 0:
                                break
                            if not loc.is_visible():
                                alt = frame.locator(selector).nth(idx)
                                if alt.count() == 0 or not alt.is_visible():
                                    continue
                                loc = alt
                            loc.scroll_into_view_if_needed(timeout=2000)
                            loc.click(timeout=3000)
                            expanded_this_round += 1
                            total_expanded += 1
                            time.sleep(0.25)
                        except Exception:
                            continue

            if expanded_this_round == 0:
                break
            time.sleep(0.5)

        return total_expanded

    @staticmethod
    def _measure_blade_overflow(page: Page) -> int:
        """
        Measure the maximum vertical scroll overflow (scrollHeight - clientHeight) across
        main blade content containers and ReactView iframes, ignoring narrow navigation sidebars.
        """
        js = """(isSubframe) => {
            let maxOverflow = 0;
            const checkEl = (el) => {
                if (!el) return;
                const sh = el.scrollHeight || 0;
                const ch = el.clientHeight || 0;
                const cw = el.clientWidth || 0;
                if (ch < 200 || cw < 360 || sh <= ch + 20) return;
                const cls = (el.className || '').toString();
                if (cls.includes('fxs-sidebar') || cls.includes('fxc-menu-list') || cls.includes('fxs-blade-nav')) {
                    return;
                }
                if (el.closest && el.closest('[role="navigation"], nav, .fxs-sidebar')) {
                    return;
                }
                const overflow = sh - ch;
                if (overflow > maxOverflow) {
                    maxOverflow = overflow;
                }
            };

            const bladeWrappers = document.querySelectorAll('.fxs-blade-content-wrapper');
            bladeWrappers.forEach(checkEl);

            const all = document.querySelectorAll('*');
            for (const el of all) {
                const st = getComputedStyle(el);
                if (st.overflowY === 'auto' || st.overflowY === 'scroll') {
                    checkEl(el);
                }
            }

            if (isSubframe && document.documentElement) {
                const docOverflow = (document.documentElement.scrollHeight || 0) - (document.documentElement.clientHeight || 0);
                if (docOverflow > maxOverflow) {
                    maxOverflow = docOverflow;
                }
            }
            return maxOverflow;
        }"""

        max_overflow = 0
        main_frame = getattr(page, "main_frame", None)
        for frame in page.frames:
            try:
                is_sub = main_frame is not None and frame != main_frame
                overflow = frame.evaluate(js, is_sub)
                if isinstance(overflow, (int, float)) and overflow > max_overflow:
                    max_overflow = int(overflow)
            except Exception:
                continue
        return max_overflow

    @classmethod
    def _expand_viewport_to_fit_blade(
        cls,
        page: Page,
        base_width: int = DEFAULT_VIEWPORT_WIDTH,
        base_height: int = DEFAULT_VIEWPORT_HEIGHT,
        max_height: int = MAX_VIEWPORT_HEIGHT,
    ) -> int:
        """
        Grow the browser viewport height so scrollable Ibiza blade containers and ReactView
        iframes expand to display all properties and expanded settings without clipping.
        Returns the final viewport height applied.
        """
        current_height = base_height
        for _ in range(2):
            overflow = cls._measure_blade_overflow(page)
            if overflow <= 20:
                break
            target_height = min(max_height, max(current_height, current_height + overflow + 140))
            if target_height <= current_height:
                break
            page.set_viewport_size({"width": base_width, "height": target_height})
            current_height = target_height
            time.sleep(0.8)

        # Reset scroll position cleanly: top of blade if everything fits, or 'Configuration settings' if capped.
        if current_height >= max_height:
            for frame in reversed(page.frames):
                try:
                    loc = frame.locator('text="Configuration settings"').first
                    if loc.count() > 0:
                        loc.evaluate("el => el.scrollIntoView({block: 'start', behavior: 'instant'})")
                        break
                except Exception:
                    continue
        else:
            reset_js = """() => {
                document.querySelectorAll('.fxs-blade-content-wrapper').forEach(el => { el.scrollTop = 0; });
                if (document.documentElement) document.documentElement.scrollTop = 0;
                if (document.body) document.body.scrollTop = 0;
            }"""
            for frame in page.frames:
                try:
                    frame.evaluate(reset_js)
                except Exception:
                    continue

        return current_height

    @staticmethod
    def _inject_visual_markup(page: Page, policy: Dict[str, Any], view_label: str) -> None:
        """Inject a non-destructive hygiene badge and focus border into the active blade."""
        is_assigned = bool(policy.get("assignments"))
        border_color = "#107c10" if is_assigned else "#d83b01"
        status_text = "ASSIGNED POLICY" if is_assigned else "UNASSIGNED / DORMANT POLICY"
        p_name = (policy.get("name") or "Policy").replace("'", "\\'")
        js = f"""() => {{
            const old = document.getElementById('intunedoc-markup-banner');
            if (old) old.remove();
            const bar = document.createElement('div');
            bar.id = 'intunedoc-markup-banner';
            bar.style.cssText = 'position:fixed;bottom:12px;right:16px;z-index:999999;background:{border_color};color:#fff;padding:6px 14px;border-radius:4px;font-family:Segoe UI,sans-serif;font-size:12px;font-weight:600;box-shadow:0 2px 8px rgba(0,0,0,0.35);';
            bar.innerText = '{status_text} • {view_label.upper()} • {p_name}';
            document.body.appendChild(bar);
        }}"""
        try:
            page.evaluate(js)
        except Exception:
            pass

    @staticmethod
    def _remove_visual_markup(page: Page) -> None:
        """Remove injected markup banner after screenshot capture."""
        try:
            page.evaluate("() => { const el = document.getElementById('intunedoc-markup-banner'); if (el) el.remove(); }")
        except Exception:
            pass

    def capture_policy_screenshots(
        self,
        policies: List[Dict[str, Any]],
        on_progress=None
    ) -> Dict[str, Dict[str, str]]:
        """
        Capture overview and expanded properties screenshots for a list of policies.
        Uses the persistent browser profile (.auth/browser_profile) to preserve Entra SSO cookies.
        Returns a mapping of policy_id -> {"overview": "/abs/path", "properties": "/abs/path"}
        """
        results: Dict[str, Dict[str, str]] = {}
        if not policies:
            return results

        cfg = load_config()
        browser_id = cfg.get("browser_id", "msedge")
        profile_dir = cfg.get("profile_dir", "Default")
        channel = "msedge" if browser_id == "msedge" else ("chrome" if browser_id == "chrome" else None)
        user_data_path = os.path.join(AUTH_DIR, "browser_profile")

        with sync_playwright() as p:
            browser = None
            context = None

            if os.path.isdir(user_data_path):
                try:
                    launch_kwargs: Dict[str, Any] = {
                        "user_data_dir": user_data_path,
                        "headless": self.headless,
                        "viewport": {"width": self.DEFAULT_VIEWPORT_WIDTH, "height": self.DEFAULT_VIEWPORT_HEIGHT},
                        "device_scale_factor": 1,
                        "args": [
                            "--disable-blink-features=AutomationControlled",
                            f"--profile-directory={profile_dir}",
                        ],
                    }
                    if channel:
                        launch_kwargs["channel"] = channel
                    context = p.chromium.launch_persistent_context(**launch_kwargs)
                except Exception:
                    context = None

            if context is None:
                auth_file = ensure_portal_session()
                try:
                    browser = p.chromium.launch(channel=channel, headless=self.headless) if channel else p.chromium.launch(headless=self.headless)
                except Exception:
                    browser = p.chromium.launch(headless=self.headless)
                context = browser.new_context(
                    storage_state=auth_file,
                    viewport={"width": self.DEFAULT_VIEWPORT_WIDTH, "height": self.DEFAULT_VIEWPORT_HEIGHT},
                    device_scale_factor=1,
                )

            page = context.pages[0] if context.pages else context.new_page()
            last_loaded_url = ""

            for idx, policy in enumerate(policies, start=1):
                p_id = policy.get("id")
                p_slug = policy.get("slug") or slugify(policy.get("name", p_id))
                category = policy.get("category", "configuration")

                if on_progress:
                    on_progress(idx, len(policies), policy.get("name", p_id))

                policy_assets_dir = os.path.join(self.assets_dir, category, p_slug)
                os.makedirs(policy_assets_dir, exist_ok=True)

                urls = build_blade_urls(policy)
                shots: Dict[str, str] = {"overview": "", "properties": ""}
                ov_path = os.path.join(policy_assets_dir, "overview.png")
                pr_path = os.path.join(policy_assets_dir, "properties.png")

                # 1. Capture Overview (always at standard 1440x900 viewport)
                try:
                    if urls["overview"] != last_loaded_url:
                        page.goto(urls["overview"], timeout=25000)
                        self._wait_for_blade_render(page)
                        last_loaded_url = urls["overview"]
                    if not self._is_login_or_error_page(page):
                        self._inject_visual_markup(page, policy, "Overview")
                        page.screenshot(path=ov_path, full_page=False)
                        self._remove_visual_markup(page)
                        shots["overview"] = ov_path
                except Exception:
                    shots["overview"] = ""
                    last_loaded_url = ""

                # 2. Capture Expanded Properties Blade
                try:
                    switched_in_place = False
                    if urls["properties"] != urls["overview"]:
                        # Prefer clicking the blade's Properties nav item in-place (SPA-safe for Apps/Scripts)
                        switched_in_place = self._activate_properties_view(page)
                        if not switched_in_place:
                            page.goto(urls["properties"], timeout=25000)
                            self._wait_for_blade_render(page)
                            last_loaded_url = urls["properties"]
                    else:
                        self._activate_properties_view(page)

                    if not self._is_login_or_error_page(page):
                        self._expand_all_accordions(page)
                        self._expand_viewport_to_fit_blade(page)
                        self._inject_visual_markup(page, policy, "Properties")
                        page.screenshot(path=pr_path, full_page=True)
                        self._remove_visual_markup(page)
                        shots["properties"] = pr_path
                except Exception:
                    shots["properties"] = ""
                finally:
                    try:
                        page.set_viewport_size({
                            "width": self.DEFAULT_VIEWPORT_WIDTH,
                            "height": self.DEFAULT_VIEWPORT_HEIGHT,
                        })
                    except Exception:
                        pass

                results[p_id] = shots

            try:
                context.close()
            except Exception:
                pass
            if browser:
                try:
                    browser.close()
                except Exception:
                    pass

        return results
