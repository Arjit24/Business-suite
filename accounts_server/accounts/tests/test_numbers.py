import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from accounts import numbers


def test_new_numbers_are_twenty_crockford_characters_with_a_kind_letter():
    business = numbers.new_number(numbers.BUSINESS)
    member = numbers.new_number(numbers.MEMBER)
    assert len(business) == len(member) == 20
    assert business[0] == "B" and member[0] == "M"
    assert set(business + member) <= set(numbers.ALPHABET)
    assert numbers.new_number(numbers.MEMBER) != member


def test_display_groups_of_four():
    assert numbers.display("B7QK4M2X9TRDE61HPZ0W") == "B7QK-4M2X-9TRD-E61H-PZ0W"


def test_typing_is_forgiving():
    assert numbers.normalise(" b7qk-4m2x 9trd-e61h-pzOw ", "B") == "B7QK4M2X9TRDE61HPZ0W"
    assert numbers.normalise("MIL0-0000-0000-0000-0000", "M") == "M110000000000000000" + "0"


@pytest.mark.parametrize(
    "text",
    ["", "B7QK-4M2X", "B7QK-4M2X-9TRD-E61H-PZ0WX", "B7QK-4M2X-9TRD-E61H-PZ0U", 12345, None],
)
def test_malformed_numbers_are_refused(text):
    with pytest.raises(numbers.BadNumber):
        numbers.normalise(text, "B")


def test_a_member_number_is_not_a_business_number():
    member = numbers.new_number(numbers.MEMBER)
    with pytest.raises(numbers.BadNumber):
        numbers.normalise(member, numbers.BUSINESS)


def test_hash_is_keyed_by_the_pepper():
    number = numbers.new_number(numbers.MEMBER)
    first = numbers.number_hash(number)
    assert len(first) == 64 and number not in first
    with override_settings(ACCOUNTS_PEPPER="another-pepper-another-pepper-0123456789"):
        assert numbers.number_hash(number) != first


@override_settings(ACCOUNTS_PEPPER="short")
def test_a_short_pepper_is_refused():
    with pytest.raises(ImproperlyConfigured):
        numbers.number_hash("M" * 20)
