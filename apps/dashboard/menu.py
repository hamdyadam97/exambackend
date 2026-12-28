"""Sidebar: grouped by the job people do, every item filtered by the user's permissions."""

# section -> (Arabic name, English name, icon)
SECTIONS = {
    'questions': ('الأسئلة', 'Questions', 'fa-circle-question'),
    'categories': ('التصنيفات', 'Categories', 'fa-folder-tree'),
    'sections': ('أقسام المواد', 'Subject sections', 'fa-layer-group'),
    'topics': ('المواضيع', 'Topics', 'fa-tags'),
    'users': ('الطلاب والحسابات', 'Students & accounts', 'fa-users'),
    'subscriptions': ('الاشتراكات', 'Subscriptions', 'fa-id-card'),
    'exam_trails': ('امتحانات الطلاب', 'Student exams', 'fa-file-pen'),
    'packages': ('الباقات', 'Packages', 'fa-box-open'),
    'discount_codes': ('أكواد الخصم', 'Discount codes', 'fa-percent'),
    'transactions': ('المدفوعات', 'Payments', 'fa-money-bill-transfer'),
    'invoices': ('الفواتير', 'Invoices', 'fa-file-invoice-dollar'),
    'support': ('طلبات الدعم', 'Support requests', 'fa-headset'),
    'contact_messages': ('رسائل التواصل', 'Contact messages', 'fa-envelope'),
    'notifications': ('الإشعارات', 'Notifications', 'fa-bell'),
    'blogs': ('المقالات', 'Articles', 'fa-newspaper'),
    'testimonials': ('آراء الطلاب', 'Testimonials', 'fa-star'),
    'settings': ('الإعدادات', 'Settings', 'fa-sliders'),
    'app_info': ('إصدارات التطبيق', 'App versions', 'fa-mobile-screen'),
    'ai_instructions': ('تعليمات الذكاء الاصطناعي', 'AI instructions', 'fa-robot'),
    # Technical tables: owner only, under "Advanced".
    'profiles': ('ملفات الطلاب', 'Student profiles', 'fa-address-card'),
    'answers': ('الاختيارات', 'Answer options', 'fa-list-ol'),
    'question_topics': ('ربط الأسئلة بالمواضيع', 'Question topics', 'fa-link'),
    'exam_section_links': ('ربط الأسئلة بالأقسام', 'Question sections', 'fa-puzzle-piece'),
    'exam_trail_details': ('إجابات الطلاب', 'Student answers', 'fa-circle-info'),
    'exam_trail_categories': ('امتحانات ← امتحان', 'Trail exams', 'fa-sitemap'),
    'exam_trail_subcategories': ('امتحانات ← تخصص', 'Trail specialties', 'fa-diagram-project'),
    'exam_trail_subsubcategories': ('امتحانات ← مادة', 'Trail subjects', 'fa-network-wired'),
    'exam_trail_sections': ('امتحانات ← قسم', 'Trail sections', 'fa-columns'),
    'exam_trail_topics': ('امتحانات ← موضوع', 'Trail topics', 'fa-hashtag'),
    'payment_types': ('طرق الدفع', 'Payment types', 'fa-wallet'),
    'money_logs': ('سجل الأموال', 'Money log', 'fa-coins'),
    'card_tokens': ('البطاقات المحفوظة', 'Saved cards', 'fa-credit-card'),
    'notification_receipts': ('قراءة الإشعارات', 'Notification reads', 'fa-envelope-open-text'),
    'otp_requests': ('رموز التحقق', 'OTP codes', 'fa-mobile-alt'),
    'reset_tokens': ('رموز استعادة كلمة المرور', 'Reset tokens', 'fa-key'),
    'audit_logs': ('سجل العمليات', 'Audit log', 'fa-history'),
}

MENU_GROUPS = [
    ('bank', 'بنك الأسئلة', 'Question bank', ['questions', 'categories', 'sections', 'topics']),
    ('students', 'الطلاب', 'Students', ['users', 'subscriptions', 'exam_trails']),
    ('sales', 'المبيعات', 'Sales', ['packages', 'discount_codes', 'transactions', 'invoices']),
    ('inbox', 'التواصل', 'Inbox', ['support', 'contact_messages', 'notifications']),
    ('content', 'محتوى الموقع', 'Website content', ['blogs', 'testimonials']),
    ('system', 'الإعدادات', 'Settings', ['settings', 'app_info', 'ai_instructions']),
    ('advanced', 'متقدم', 'Advanced', [
        'profiles', 'answers', 'question_topics', 'exam_section_links', 'exam_trail_details',
        'exam_trail_categories', 'exam_trail_subcategories', 'exam_trail_subsubcategories',
        'exam_trail_sections', 'exam_trail_topics', 'payment_types', 'money_logs', 'card_tokens',
        'notification_receipts', 'otp_requests', 'reset_tokens', 'audit_logs',
    ]),
]


def section_label(section, lang='ar'):
    entry = SECTIONS.get(section)
    if not entry:
        return section
    return entry[1] if lang.startswith('en') else entry[0]


def section_icon(section):
    return SECTIONS.get(section, (None, None, 'fa-circle'))[2]


def can_view(user, section):
    from apps.dashboard.registry import DASHBOARD_MODELS

    config = DASHBOARD_MODELS.get(section)
    if not config:
        return False
    meta = config['model']._meta
    return user.is_superuser or user.has_perm(f'{meta.app_label}.view_{meta.model_name}')


def get_menu_groups(request):
    from django.utils.translation import get_language

    user = request.user
    lang = get_language() or 'ar'
    groups = []
    for key, label_ar, label_en, sections in MENU_GROUPS:
        if key == 'advanced' and not user.is_superuser:
            continue
        items = [{
            'section': s,
            'label': section_label(s, lang),
            'icon': section_icon(s),
            'url': f'/admin/{s}/',
        } for s in sections if can_view(user, s)]
        if items:
            groups.append({'key': key, 'label': label_en if lang.startswith('en') else label_ar, 'items': items,
                           'collapsed': key == 'advanced'})
    return groups
