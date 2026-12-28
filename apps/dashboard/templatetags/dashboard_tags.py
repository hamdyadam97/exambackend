from collections import defaultdict
from django import template
from apps.dashboard.registry import DASHBOARD_MODELS
from apps.dashboard.arabic import to_arabic
from apps.dashboard.menu import get_menu_groups

register = template.Library()


@register.filter
def dashboard_attr(obj, field_name):
    """Return a friendly Arabic value for an object's field/method/property by name."""
    if obj is None or field_name is None:
        return '-'
    display_method = getattr(obj, f'get_{field_name}_display', None)
    if callable(display_method):
        return to_arabic(display_method())
    value = getattr(obj, field_name, None)
    if callable(value):
        value = value()
    if value is None:
        return '-'
    return to_arabic(value)


@register.filter
def field_verbose(model_meta, field_name):
    """Return the Arabic verbose name of a model field."""
    try:
        return to_arabic(model_meta.get_field(field_name).verbose_name)
    except Exception:
        return to_arabic(field_name)


@register.filter
def ar(value):
    return to_arabic(value)


@register.inclusion_tag('dashboard/menu.html', takes_context=True)
def dashboard_menu(context):
    groups = defaultdict(list)
    for section, config in DASHBOARD_MODELS.items():
        app = config['model']._meta.app_config.verbose_name or config['model']._meta.app_label
        groups[to_arabic(app)].append({
            'section': section,
            'verbose_name': to_arabic(config['verbose_name']),
        })
    return {
        'groups': dict(groups),
        'current_section': context.get('section'),
        'request': context.get('request'),
    }


@register.simple_tag(takes_context=True)
def admin_menu(context):
    """Return grouped, permission-filtered menu items."""
    request = context.get('request')
    if not request:
        return []
    return get_menu_groups(request)


@register.simple_tag
def cell(obj, col):
    """One table cell as readable HTML: plain text, yes/no marks, coloured status, dates."""
    from datetime import date, datetime
    from django.utils import timezone
    from django.utils.html import format_html
    from apps.dashboard.labels import plain, raw_value

    value = getattr(obj, col, None)
    if col == 'status':
        active = value in (1, True, 'active')
        label = ('نشط' if active else 'موقوف') if value in (0, 1, True, False) else raw_value(obj, col)
        cls = 'bg-emerald-50 text-emerald-700 ring-emerald-600/20 dark:bg-emerald-500/10 dark:text-emerald-300' if active else \
            'bg-slate-100 text-slate-600 ring-slate-500/20 dark:bg-slate-700/50 dark:text-slate-300'
        return format_html('<span class="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-1 text-xs font-semibold ring-1 ring-inset {}">'
                           '<span class="h-1.5 w-1.5 rounded-full {}"></span>{}</span>',
                           cls, 'bg-emerald-500' if active else 'bg-slate-400', label)
    if col == 'needs_review':
        if value:
            return format_html('<span class="inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-700 ring-1 ring-inset ring-amber-600/20 dark:bg-amber-500/10 dark:text-amber-300">'
                               '<i class="fa-solid fa-flag text-[10px]"></i> {}</span>', 'مراجعة')
        return format_html('<span class="text-slate-300 dark:text-slate-600">—</span>')
    if isinstance(value, bool):
        if value:
            return format_html('<i class="fa-solid fa-circle-check text-emerald-500" title="{}"></i>', 'نعم')
        return format_html('<span class="text-slate-300 dark:text-slate-600">—</span>')
    shown = raw_value(obj, col)
    if shown is None or shown == '':
        return format_html('<span class="text-slate-300 dark:text-slate-600">—</span>')
    if isinstance(shown, datetime):
        shown = timezone.localtime(shown) if timezone.is_aware(shown) else shown
        return format_html('<span class="whitespace-nowrap tabular-nums">{}</span>', shown.strftime('%Y-%m-%d'))
    if isinstance(shown, date):
        return format_html('<span class="whitespace-nowrap tabular-nums">{}</span>', shown.strftime('%Y-%m-%d'))
    if col == 'difficulty':
        colors = {1: 'text-emerald-600', 2: 'text-amber-600', 3: 'text-rose-600'}
        return format_html('<span class="font-medium {}">{}</span>', colors.get(value, ''), shown)
    text = plain(shown)
    if col in ('text_question', 'notes', 'answer_option', 'description', 'message', 'question', 'value'):
        return format_html('<span dir="auto" class="line-clamp-2 block max-w-2xl text-start leading-6" title="{}">{}</span>', text[:500], text[:240])
    direction = 'ltr' if col in ('phone', 'mobile', 'email', 'code', 'invoice_number') else 'auto'
    return format_html('<span dir="{}" class="line-clamp-1" title="{}">{}</span>', direction, text[:200], text[:120])


@register.simple_tag
def question_path(obj):
    parts = [c.name for c in (getattr(obj, 'category', None), getattr(obj, 'sub_category', None)) if c]
    return ' › '.join(parts)


@register.filter
def split(value, sep=','):
    return str(value).split(sep)


@register.filter
def is_checkbox(field):
    from django import forms
    return isinstance(field.field.widget, forms.CheckboxInput)


@register.filter
def checkbox_fields(form):
    return [f for f in form.visible_fields() if is_checkbox(f)]


WIDE_FIELDS = {'description', 'content', 'message', 'notes', 'text_question', 'instructions', 'body', 'reply', 'answer', 'groups'}


@register.filter
def is_wide(field):
    from django import forms
    widget = field.field.widget
    return field.name in WIDE_FIELDS or isinstance(widget, (forms.Textarea, forms.CheckboxSelectMultiple))
