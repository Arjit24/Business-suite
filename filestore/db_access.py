"""Database access to uploaded files (core.db_access).

Pages check who may see the record a file belongs to before serving it; in
the database anyone signed in may read a file by its name (People documents
are encrypted in step 10). Only those who upload files may add, replace or
remove them: receipts, product pictures, staff documents, the logo (Managers),
and Owners
(restores, the Files page).
"""

from core.db_access import EVERYONE, grant, read
from core.roles import Role

FILE = "filestore.StoredFile"
UPLOAD = ["SELECT", "INSERT", "UPDATE", "DELETE"]

grants = [
    read(EVERYONE, FILE),
    grant("expenses.record_expenses", UPLOAD, FILE),
    grant("inventory.manage_inventory", UPLOAD, FILE),
    grant("people.manage_people", UPLOAD, FILE),
    grant(Role.MANAGER, UPLOAD, FILE),  # the business's logo (core.logo)
    grant(Role.OWNER, UPLOAD, FILE),
]
