import yaml

from pathlib import Path

SETTINGS = Path(__file__).resolve().parent.parent / "config" / "athlete.yaml"


def test_settings_are_dated_and_sane():
    entries = yaml.safe_load(SETTINGS.read_text())["settings"]
    dates = [e["valid_from"] for e in entries]
    assert dates == sorted(dates) and len(set(dates)) == len(dates)
    for e in entries:
        assert 25 <= e["resting_hr"] < e.get("lthr", e["max_hr"]) <= e["max_hr"] <= 230
    latest = entries[-1]
    assert latest["max_hr"] == 186 and latest["lthr"] == 166 and latest["zones_from"] == "lthr"
