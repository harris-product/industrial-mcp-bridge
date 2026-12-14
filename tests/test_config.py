from pathlib import Path

import pytest
import yaml

from industrial_bridge.tags import ConfigError, load_config

CONFIG = Path(__file__).parent.parent / "config" / "pump_skid.yaml"


def write(tmp_path, tags, **top):
    path = tmp_path / "tags.yaml"
    path.write_text(yaml.safe_dump({"write_mode": "guarded", **top, "tags": tags}))
    return path


def problems(tmp_path, tags, **top):
    with pytest.raises(ConfigError) as e:
        load_config(write(tmp_path, tags, **top))
    return e.value.problems


def test_example_config_is_valid():
    assert set(load_config(CONFIG).tags) >= {"tank_level", "pump_running", "pump_speed_sp"}


@pytest.mark.parametrize(
    "tag,msg",
    [
        ({"address": 2, "max_stp": 20}, "unknown key(s) 'max_stp'"),
        ({"address": 2, "writeable": True}, "unknown key(s) 'writeable'"),
        ({"unit": "%"}, "'address' is required"),
        ({"address": 70000}, "outside the Modbus range"),
        ({"address": 2, "type": "float32"}, "type 'float32' is not one of"),
        ({"address": 2, "min": 100, "max": 0}, "min 100 is greater than max 0"),
        ({"address": 2, "max_step": 0}, "max_step must be greater than 0"),
        ({"address": 2, "scale": 0}, "scale must be greater than 0"),
        ({"address": 2, "max": "100%"}, "max must be a number"),
        ({"address": 1, "type": "bool", "max": 1}, "would be ignored on a bool tag"),
        ({"address": 2, "requires": ["level > ten"]}, "Bad interlock condition"),
    ],
)
def test_bad_tag_is_explained(tmp_path, tag, msg):
    found = problems(tmp_path, {"t": tag})
    assert len(found) == 1
    assert found[0].startswith("t: ") and msg in found[0]


def test_duplicate_address_is_rejected(tmp_path):
    found = problems(tmp_path, {"a": {"address": 3}, "b": {"address": 3}})
    assert found == ["b: address 3 is already used by a"]


def test_interlock_on_unknown_or_bool_tag(tmp_path):
    found = problems(tmp_path, {
        "run": {"address": 1, "type": "bool", "writable": True,
                "requires": ["levl >= 10", "estop == 2"]},
        "estop": {"address": 2, "type": "bool"},
    })
    assert "run: interlock refers to unknown tag 'levl'" in found
    assert any("compares a bool tag" in p for p in found)


def test_all_problems_reported_at_once(tmp_path):
    found = problems(tmp_path, {"a": {"address": 1, "max_stp": 5}, "b": {"type": "real"}},
                     write_mode="yolo")
    assert len(found) == 4  # write_mode, a's typo, b's missing address and bad type
    with pytest.raises(ConfigError, match="4 problem"):
        load_config(write(tmp_path, {"a": {"address": 1, "max_stp": 5},
                                     "b": {"type": "real"}}, write_mode="yolo"))


def test_missing_tags_section(tmp_path):
    assert problems(tmp_path, {}) == [
        "'tags' must be a non-empty mapping of tag name to settings"
    ]
