"""The one place the billing code asks "what time is it?".

Tests patch `consultations.clock.now` to move time forward instead of sleeping.
"""
from django.utils import timezone


def now():
    return timezone.now()
