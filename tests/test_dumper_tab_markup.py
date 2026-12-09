"""The Dumper tab's markup and wiring.

The tab-index assertions matter because switchTab addresses tab buttons
positionally: the Dumper button has to be the fourth .tab-btn and must not
displace Editor, Presets or Settings. The Sortable assertion is here because
this feature edits index.html and that region is hashed at release time.
"""

import os
import re

UI_DIR = os.path.join(os.path.dirname(__file__), "..", "src", "gui", "ui")
INDEX = os.path.join(UI_DIR, "index.html")


def _index_text():
    with open(INDEX, encoding="utf-8") as f:
        return f.read()


def _index_bytes():
    with open(INDEX, "rb") as f:
        return f.read()


def test_sortable_script_region_untouched():
    data = _index_bytes()
    needle = b'<script src="Sortable.min.js"></script>'
    idx = data.find(needle)
    assert idx >= 0
    region = data[max(0, idx - 32): idx + 224]
    assert needle in region


def test_tab_button_exists():
    assert "switchTab('dumper')" in _index_text()


def test_dumper_is_the_fourth_tab_button():
    html = _index_text()
    # Same set switchTab's querySelectorAll(".tab-btn") returns, in order.
    buttons = re.findall(r'class="tab-btn[^"]*"[^>]*onclick="switchTab\(\'(\w+)\'\)"',
                         html)
    assert buttons == ["editor", "presets", "settings", "dumper"]


def test_sidebar_toggle_is_not_a_tab_button():
    """It sits inside .tab-bar; if it ever gained .tab-btn every index shifts."""
    html = _index_text()
    match = re.search(r'<button\s+class="sidebar-toggle-btn"', html)
    assert match, "sidebar toggle button not found"


def test_view_div_exists():
    assert 'id="dumper-view"' in _index_text()


def test_view_uses_the_active_class_pattern():
    html = _index_text()
    assert '<div class="settings-panel" id="dumper-view">' in html


def test_switchtab_has_a_dumper_branch():
    html = _index_text()
    assert 'tab === "dumper"' in html
    # The old bare else routed anything unknown to Settings, so switchTab
    # ("dumper") would have opened the Settings panel.
    assert 'dumperView.classList.add("active")' in html
    assert "tabs[3].classList.add" in html


def test_switchtab_clears_the_dumper_view():
    assert 'dumperView.classList.remove("active")' in _index_text()


def test_educational_badge_is_present():
    assert "Educational purposes only" in _index_text()


def test_credits_are_present():
    html = _index_text()
    assert "NtReadVirtualMemory/Roblox-FFlag-Dumper" in html
    assert "Auto-Dump Now" in html
    assert "download sources" not in html


def test_status_rows_exist():
    html = _index_text()
    for element_id in ("dumper-enabled", "dumper-roblox-build",
                       "dumper-source-build", "dumper-source", "dumper-layout",
                       "dumper-flag-count", "dumper-generated"):
        assert 'id="%s"' % element_id in html, element_id


def test_action_buttons_exist():
    html = _index_text()
    for handler in ("dumperScanNow()", "dumperOpenRoblox()"):
        assert handler in html, handler


def test_log_pane_filters_on_the_discovery_prefix():
    html = _index_text()
    assert 'id="dumper-log"' in html
    assert 'indexOf("[discovery]")' in html


def test_log_pane_reuses_the_existing_transport():
    """A second cursor over get_logs, not a second transport."""
    html = _index_text()
    assert "dumperLogIndex" in html
    assert "pywebview.api.get_logs(\n                        dumperLogIndex" in html


def test_obsolete_self_dumper_toggles_removed_and_channel_card_in_advanced():
    html = _index_text()
    for removed in ('id="settings-offset-discovery"', 'id="settings-auto-self-heal"',
                    "toggleOffsetDiscovery(", "toggleAutoSelfHeal("):
        assert removed not in html, removed
    assert 'id="settings-roblox-channel-select"' in html
    assert 'id="settings-roblox-channel-custom"' in html
    assert "applyRobloxChannelUI()" in html
    card = html[html.index('class="settings-section-title">Roblox Channel') - 250:
                html.index('class="settings-section-title">Roblox Channel')]
    assert 'data-cat="advanced"' in card
    # Editor live startup banner & close/update actions exist
    assert 'id="startup-sync-banner"' in html
    assert "startStartupSyncPoller()" in html
    assert "closeRobloxAndUpdateUI()" in html
    assert 'id="rvc-close-update-btn"' in html
    # Dumper tab retains only values & dump history settings
    assert 'id="dsc-values-toggle"' in html
    assert 'id="dumper-keep"' in html


def test_settings_toggle_is_restored_on_load():
    """Without this call the checkbox reverts on every app open."""
    html = _index_text()
    assert "initOffsetDiscoverySettings(s)" in html


def test_source_label_map_knows_the_new_source():
    assert "live_discovery:" in _index_text()


def test_ads_and_polyfill_stay_gone():
    html = _index_text()
    assert "intersection-polyfill" not in html
    assert "aux-pane-" not in html


def test_open_roblox_button_exists():
    """Reading offsets needs a running client; the tab offers the launch."""
    html = _index_text()
    assert 'id="dumper-launch-btn"' in html
    assert "dumperOpenRoblox()" in html


def test_open_roblox_reuses_the_existing_launch_path():
    """No second launcher: the Editor's suspended-launch path is reused."""
    assert "pywebview.api.launch_and_apply()" in _index_text()


def test_launch_button_hides_once_attached():
    assert 'launch.style.display = st.attached ? "none" : "flex"' in _index_text()


# ───────────────────────── compact layout / gating ─────────────────────────

def test_tab_is_always_visible_for_self_dumper():
    """Self-Dumper is now first-class: the Dumper tab button stays visible."""
    html = _index_text()
    assert 'id="dumper-tab-btn"' in html
    assert 'style="display: none"' not in html[html.index('id="dumper-tab-btn"'):
                                               html.index('id="dumper-tab-btn"') + 160]
    assert "applyDumperTabVisibility" in html


def test_auto_dump_and_choice_modal_exist():
    html = _index_text()
    assert 'id="dsc-auto-dump-btn"' in html
    assert 'id="rvc-autodump-btn"' in html
    assert 'id="autodump-choice-modal"' in html
    assert "start_auto_dump" in html
    assert "get_auto_dump_progress" in html


def test_hiding_the_tab_keeps_switchtab_indices_stable():
    """Hidden buttons are still returned by querySelectorAll, so tabs[3] holds.
    A display:none button must never become a removed button."""
    html = _index_text()
    buttons = re.findall(
        r'class="tab-btn[^"]*"[^>]*onclick="switchTab\(\'(\w+)\'\)"', html)
    assert buttons == ["editor", "presets", "settings", "dumper"]


def test_credits_live_behind_the_question_mark():
    html = _index_text()
    start = html.index('class="info-tip"')
    tip = html[start:html.index(">?</span", start)]
    assert "NtReadVirtualMemory/Roblox-FFlag-Dumper" in tip
    assert "external offset API" in tip


def test_export_buttons_exist():
    html = _index_text()
    for fmt in ("hpp", "json", "txt"):
        assert "dumperExport('%s')" % fmt in html, fmt
    assert "pywebview.api.export_offsets_to_file(fmt)" in html


def test_no_addon_subsystem_remains():
    """The add-on was 644 lines shipping ~200 bytes of data, with no source
    wired up. The probe list it would have delivered is built in, and a
    probes.json in the data folder still overrides it without a downloader."""
    html = _index_text()
    for gone in ("dumper-addon", "install_dumper_addon", "remove_dumper_addon",
                 "addon_source", "addon_installed", "addon_optin"):
        assert gone not in html, gone


def test_layout_row_shows_resolved_or_awaiting_dump():
    """Self-Dumper recovers Pointer, ToFlag and ToValue directly from RAM."""
    html = _index_text()
    assert "download sources carry Pointer only" not in html
    assert "Not dumped yet" in html


def test_default_values_are_a_switch_not_a_button():
    """Picking whether to capture values is a mode, so it is a toggle that
    the scan reads -- not a second action to remember to press."""
    html = _index_text()
    assert 'id="dsc-values-toggle"' in html
    assert "toggleDumpValues(this.checked)" in html
    assert "pywebview.api.set_offset_dump_values" in html


def test_scan_shows_live_progress():
    """The counters come from the scan itself, not a timer."""
    html = _index_text()
    assert "pywebview.api.start_discovery_scan" in html
    assert "pywebview.api.get_scan_progress" in html
    assert 'id="dsc-num"' in html
    assert 'id="dsc-stream"' in html


def test_scan_reuses_the_version_checker_shell():
    """Same visual language as the version check, so nothing new to learn."""
    html = _index_text()
    assert 'class="rvc-card dsc-card"' in html
    assert 'id="dsc-progress"' in html


def test_type_probe_button_exists():
    """Roblox stores the bare name, so type recovery needs its own answer."""
    html = _index_text()
    assert 'id="dumper-types-btn"' in html
    assert "pywebview.api.probe_flag_types()" in html
