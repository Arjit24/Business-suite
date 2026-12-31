"""Extension points: places where the core and the modules let a switched-on
module or plugin add to what they do, without either importing the other.

A module or plugin answers a hook in its manifest:

    manifest = ModuleManifest(..., hooks={"orders.document_taxes": "plugins.x.hooks.taxes"})

and the code that owns the hook calls `collect(...)` or `pipe(...)`. Only
switched-on apps take part. A hook that raises is a bug in that plugin: the
error is logged and the hook skipped, so a broken plugin can't take the
suite down (tests set SUITE_HOOKS_RAISE to see the error instead).
"""

import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.utils.module_loading import import_string

log = logging.getLogger(__name__)

# Every hook, with how it's called and what it returns. core.E016 refuses others.
HOOKS = {
    "form.extra_fields": (
        "(form_key, instance) → list of ExtraField. Adds fields to a form: "
        "'contacts.contact', 'inventory.product' or 'core.businessprofile'."
    ),
    "page.extra_rows": (
        "(page_key, instance) → list of (label, value). Adds facts to a page: "
        "'contacts.contact', 'inventory.product', 'orders.document' or 'people.employee'. "
        "Anyone who may see the page sees the rows, so add nothing private."
    ),
    "orders.document_taxes": (
        "pipe(taxes, document=…) → taxes. `taxes` is a list of TaxLine, one per tax "
        "on the document's lines, with the amount it applies to (`base`); return the "
        "list to store on the document (e.g. split GST into CGST and SGST, keeping "
        "each one's base with dataclasses.replace)."
    ),
    "daily.tasks": (
        "() → list of str. Runs once a day (core.daily): make recurring invoices, "
        "send reminders. Return a line per thing done."
    ),
    "keys.sync": (
        "(user=None) → None. Someone's keys or role changed (core.user_keys), or "
        "someone just opened theirs: re-seal what the module keeps for people, "
        "with the keys of whoever is signed in (core.user_keys.private_keys())."
    ),
    "guide.steps": (
        "() → list of GuideStep. Steps of the getting-started guide on the "
        "dashboard (guide.steps): what to set up first in this module, ticked off "
        "by its own data. The guide shows each person only the steps they may do."
    ),
    "orders.pdf": (
        "(document) → dict with any of: title, seller_lines, buyer_lines, "
        "columns [(heading, function(line) → str)], notes."
    ),
}


@dataclass
class TaxLine:
    """A tax as it will be stored on a document."""

    name: str
    rate: object  # Decimal percentage
    tax_rate: object = None  # the TaxRate it came from, if any
    base: object = None  # the amount it applies to (None: the document's subtotal)
    amount: object = None  # worked out afterwards from base and rate


@dataclass
class GuideStep:
    """A step of the getting-started guide (the "guide.steps" hook)."""

    key: str  # unique, e.g. "contacts.first"
    title: str  # "Add your customers and vendors"
    text: str  # a sentence on why, shown under the title
    url_name: str  # where to do it, e.g. "contacts:create"
    action: str  # the button: "Add a contact"
    done: object  # bool, or a function returning one (only called for people who see the step)
    order: int = 50  # place in the list: core's are 10, 20 (first) and 90 (last)
    icon: str = "arrow-right"  # a name from static/vendor/lucide/sprite.svg
    url_args: tuple = ()
    # Who sees it: "<app_label>.<codename>", a core.roles.Role, or "" for everyone.
    permission: object = ""
    also: tuple = ()  # a second link: (label, url_name) or (label, url_name, url_args)
    optional: bool = False  # left undone, it doesn't keep the guide on the dashboard


@dataclass
class ExtraField:
    """A form field a plugin adds, and how to load and save its value."""

    name: str  # form field name; prefix it with the plugin key to avoid clashes
    field: object  # a django.forms.Field
    initial: object = None
    save: object = None  # function(instance, value), called after the form saves
    after: str = ""  # show it after this field (default: at the end)
    extra: dict = field(default_factory=dict)


def _answers(name):
    if name not in HOOKS:
        raise KeyError(f"Unknown hook {name!r}")
    from core.modules import enabled_manifests

    for manifest in enabled_manifests():
        target = manifest.hooks.get(name)
        if target:
            yield manifest, import_string(target)


def _run(manifest, name, function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except Exception:
        if getattr(settings, "SUITE_HOOKS_RAISE", False):
            raise
        log.exception("Hook %s of %s failed; skipped", name, manifest.key)
        return None


def collect(name, *args, **kwargs) -> list:
    """Call every answer to the hook; return their results, flattened when
    they're lists, without the Nones."""
    results = []
    for manifest, function in _answers(name):
        result = _run(manifest, name, function, *args, **kwargs)
        if result is None:
            continue
        if isinstance(result, list):
            results.extend(result)
        else:
            results.append(result)
    return results


def pipe(name, value, **kwargs):
    """Pass `value` through every answer in turn; each returns the new value."""
    for manifest, function in _answers(name):
        result = _run(manifest, name, function, value, **kwargs)
        if result is not None:
            value = result
    return value


class ExtraFieldsMixin:
    """For a ModelForm: adds the fields plugins offer through "form.extra_fields"
    and saves them after the form saves. Set `extra_fields_key` on the form."""

    extra_fields_key = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance = self.instance if self.instance.pk else None
        self.extra_fields = collect("form.extra_fields", self.extra_fields_key, instance)
        for extra in self.extra_fields:
            extra.field.initial = extra.initial
            self.fields[extra.name] = extra.field
            if extra.after and extra.after in self.fields:
                order = [n for n in self.fields if n != extra.name]
                order.insert(order.index(extra.after) + 1, extra.name)
                self.order_fields(order)

    def save(self, commit=True):
        instance = super().save(commit=commit)
        if commit:
            self.save_extra_fields(instance)
        return instance

    def save_extra_fields(self, instance):
        for extra in self.extra_fields:
            if extra.save is not None and extra.name in self.cleaned_data:
                extra.save(instance, self.cleaned_data[extra.name])
