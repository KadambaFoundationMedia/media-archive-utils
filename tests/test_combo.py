"""Every dropdown in the portal is made searchable and resettable by one shared script."""

from pathlib import Path

MANAGER = Path(__file__).resolve().parents[1] / "mam" / "manager"


def test_base_template_loads_the_shared_combo_script():
    base = (MANAGER / "templates" / "base.html").read_text()
    assert "/static/combo.js" in base
    assert base.index("combo.js") < base.index("/static/app.js")


def test_no_template_opts_out_of_the_combo():
    for path in (MANAGER / "templates").glob("*.html"):
        assert "data-no-combo" not in path.read_text(), path.name


def test_combo_script_handles_late_selects_and_reset():
    js = (MANAGER / "static" / "combo.js").read_text()
    assert "MutationObserver" in js  # selects added by HTMX
    assert "mam-combo-reset" in js and "dataset.default" in js
