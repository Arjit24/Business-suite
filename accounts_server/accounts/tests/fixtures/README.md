`labels.json` was made by the app's own code, `core.orvel_members.encrypt_label` (Phase 8
step 4, PR #34), so the Owner pages' browser code is tested against what the app really
sends. To remake it, run on a checkout of the app with that code:

```python
from core import orvel_members

orvel_members.encrypt_label("B7QK-4M2X-9TRD-E61H-PZ0W", "Priya Shah (priya)")
```

`other_business_label` was sealed with another business number (`BZZZ-YYYY-XXXX-WWWW-VVVV`),
so it must not open.
