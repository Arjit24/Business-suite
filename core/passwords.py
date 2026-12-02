"""Password rules that only apply in team mode.

In team mode a person's password also opens their own login to the shared
database (core.team_login), where someone could try passwords directly and
two-step sign-in doesn't stand in the way. So team mode asks for longer
passwords. Common passwords are refused on every install already, offline,
by Django's CommonPasswordValidator (a bundled list of 20,000).
"""

from django.core.exceptions import ValidationError
from django.utils.translation import ngettext

TEAM_MIN_LENGTH = 12


class TeamModeLengthValidator:
    def __init__(self, min_length=TEAM_MIN_LENGTH, always=False):
        self.min_length = min_length
        self.always = always  # check even before team mode is on (moving in)

    def _applies(self) -> bool:
        from core import team

        return self.always or team.is_on()

    def validate(self, password, user=None):
        if self._applies() and len(password) < self.min_length:
            raise ValidationError(
                ngettext(
                    "Your team shares a database, so passwords need at least %(min_length)d "
                    "character. A few unrelated words make a good one.",
                    "Your team shares a database, so passwords need at least %(min_length)d "
                    "characters. A few unrelated words make a good one.",
                    self.min_length,
                ),
                code="password_too_short_for_team",
                params={"min_length": self.min_length},
            )

    def get_help_text(self):
        if not self._applies():
            return ""
        return (
            f"In team mode your password must have at least {self.min_length} characters. "
            "A few unrelated words make a good one."
        )
