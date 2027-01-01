"""Regression guard for the copy-ready profile-mapping template shipped in
examples/aedifico-profiles.example.json (docs/local-profiles.md convention).

The template is the third-party onboarding artifact for the OPSEC alias
mapping; this test pins it to the runtime alias set so drift fails CI instead
of silently degrading fresh deployments back to generic aliases.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aedifico_profiles


def _load_example():
    example = Path(__file__).resolve().parent / "examples" / "aedifico-profiles.example.json"
    assert example.is_file(), "copy-ready template examples/aedifico-profiles.example.json is missing"
    return json.loads(example.read_text(encoding="utf-8")), example


def test_example_template_covers_every_alias():
    """Template keys must match ALIASES exactly and pass loader validation."""
    data, example = _load_example()
    assert set(data) == set(aedifico_profiles.ALIASES), (
        f"template aliases drifted from runtime: {sorted(set(data) ^ set(aedifico_profiles.ALIASES))}"
    )
    aedifico_profiles._validate(data, example)


def test_example_template_values_are_editable_placeholders():
    """Values must be placeholders the docs validation snippet can detect.

    docs/local-profiles.md flags any value containing '<' as an unedited
    placeholder; if the template stops using that convention the documented
    check silently passes a broken copy, so pin the convention here too.
    """
    data, _ = _load_example()
    for alias in aedifico_profiles.ALIASES:
        value = data[alias]
        assert isinstance(value, str) and "<" in value, (
            f"{alias} template value must remain an editable '<...>' placeholder"
        )