"""SQL compilers of the team database backend.

In team mode Staff and Managers may not read `core_user.password` (Phase 7
step 7), yet Django selects every column of a user, also when another model
joins it (`select_related("owner")`). While the connection's login may not
read the column, these compilers read it through `orvel_gate.password_of(id)`
instead, which gives the hash to its own person (and to Owners), and NULL to
everyone else. Nothing changes for Owners, the admin login, or outside team
mode.
"""

from django.db.backends.postgresql import compiler as base
from django.db.models.expressions import Col

SECRET_COLUMNS = {("core_user", "password"): "orvel_gate.password_of"}


class _ReadsSecretsThroughFunctions:
    def compile(self, node):
        if isinstance(node, Col):
            target = node.target
            function = SECRET_COLUMNS.get((target.model._meta.db_table, target.column))
            if function is not None and self.connection.hides_secrets():
                pk = self.quote_name_unless_alias(target.model._meta.pk.column)
                if node.alias:
                    pk = f"{self.quote_name_unless_alias(node.alias)}.{pk}"
                return f"{function}({pk})", []
        return super().compile(node)


class SQLCompiler(_ReadsSecretsThroughFunctions, base.SQLCompiler):
    pass


class SQLInsertCompiler(_ReadsSecretsThroughFunctions, base.SQLInsertCompiler):
    pass


class SQLDeleteCompiler(_ReadsSecretsThroughFunctions, base.SQLDeleteCompiler):
    pass


class SQLUpdateCompiler(_ReadsSecretsThroughFunctions, base.SQLUpdateCompiler):
    pass


class SQLAggregateCompiler(_ReadsSecretsThroughFunctions, base.SQLAggregateCompiler):
    pass
