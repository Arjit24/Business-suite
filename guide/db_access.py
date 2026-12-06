"""Database access for the getting-started guide (core.db_access): each
person hides or shows their own guide."""

from core.db_access import EVERYONE, Policy, write

grants = [write(EVERYONE, "guide.Dismissal")]
policies = [Policy("guide.Dismissal", "own", "ALL", using="user_id = {me} OR {role[owner]}")]
