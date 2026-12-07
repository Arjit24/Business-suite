"""The dashboard's sections (core.modules.DASHBOARD_SECTIONS), filled with
the switched-on modules' stat tiles and widgets."""

from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from core.modules import DASHBOARD_SECTIONS

register = template.Library()


@register.simple_tag(takes_context=True)
def dashboard_sections(context, manifests):
    """[{key, title, note, stats, widgets}] in DASHBOARD_SECTIONS order. Each
    module's templates are rendered here, in this page's context, so a section
    whose modules show this person nothing (no permission) is left out."""
    engine = context.template.engine
    found = {}
    for manifest in sorted(manifests, key=lambda m: m.dashboard_order):
        for kind in ("stats", "widget"):
            name = getattr(manifest, f"dashboard_{kind}")
            if not name:
                continue
            html = engine.get_template(name).render(context).strip()
            if html:
                part = found.setdefault(manifest.dashboard_section, {"stats": [], "widget": []})
                wrapped = format_html(
                    '<div class="tone-{}" style="display:contents">{}</div>',
                    manifest.key,
                    mark_safe(html),  # noqa: S308 (rendered by the template engine)
                )
                part[kind].append(wrapped)
    return [
        {
            "key": key,
            "title": title,
            "note": note,
            "stats": mark_safe("".join(found[key]["stats"])),  # noqa: S308
            "widgets": mark_safe("".join(found[key]["widget"])),  # noqa: S308
        }
        for key, title, note in DASHBOARD_SECTIONS
        if key in found
    ]
