import pytest

from marketplace.channels import CHANNELS, channel_key, channel_label


@pytest.mark.parametrize("key", list(CHANNELS))
def test_a_known_marketplace_is_recognized_by_key_or_name(key):
    assert channel_key(key) == channel_key(CHANNELS[key]) == key
    assert channel_key(f"  {CHANNELS[key].upper()} ") == key


def test_any_other_marketplace_keeps_its_own_name():
    assert channel_key("  Estate   sale ") == "Estate sale"
    assert channel_label("Estate sale") == "Estate sale"


@pytest.mark.parametrize("text", ["", "   ", "x" * 61, "Flea\x00market"])
def test_a_marketplace_needs_a_usable_name(text):
    with pytest.raises(ValueError):
        channel_key(text)
