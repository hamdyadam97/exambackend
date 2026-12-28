"""Arabic names for fields and plain display of values, shared by lists, forms, export and import."""
import re
from datetime import date, datetime

from django.utils import timezone
from django.utils.html import strip_tags

from apps.dashboard.arabic import to_arabic

# Field name -> Arabic label (checked before the model's own verbose name).
FIELD_LABELS = {
    'id': 'الرقم',
    'text_question': 'السؤال',
    'notes': 'الشرح',
    'hint': 'تلميح',
    'status': 'الحالة',
    'question_type': 'نوع السؤال',
    'answer_type': 'نوع الإجابة',
    'difficulty': 'الصعوبة',
    'category': 'الامتحان',
    'sub_category': 'التخصص',
    'sub_subcategory': 'المادة',
    'needs_review': 'يحتاج مراجعة',
    'review_note': 'ملاحظة المراجعة',
    'keep_answer_order': 'ترتيب الاختيارات ثابت',
    'exam_year': 'سنة الامتحان',
    'source_id': 'رقم المنصة القديمة',
    'question_has_image': 'فيه صورة',
    'question_image': 'صورة السؤال',
    'answer_has_image': 'الإجابة فيها صورة',
    'answer_image': 'صورة الإجابة',
    'correct_answer': 'الإجابة الصحيحة',
    'show_answer_explanation': 'إظهار الشرح',
    'show_hint': 'إظهار التلميح',
    'show_answer': 'إظهار الإجابة',
    'show_video': 'إظهار الفيديو',
    'video_link': 'رابط الفيديو',
    'time_minutes': 'الوقت (دقائق)',
    'sort_order': 'الترتيب',
    'answer_option': 'نص الاختيار',
    'question': 'السؤال',
    'topic': 'الموضوع',
    'section': 'القسم',
    'name': 'الاسم',
    'title': 'العنوان',
    'level': 'المستوى',
    'parent': 'يتبع',
    'order': 'الترتيب',
    'is_top': 'مميز',
    'phone': 'الموبايل',
    'full_name': 'الاسم',
    'first_name': 'الاسم الأول',
    'last_name': 'اسم العائلة',
    'email': 'البريد الإلكتروني',
    'role_type': 'نوع الحساب',
    'is_staff': 'موظف',
    'is_superuser': 'مالك',
    'is_active': 'مفعّل',
    'date_joined': 'تاريخ التسجيل',
    'last_login': 'آخر دخول',
    'is_phone_verified': 'الموبايل متأكد',
    'is_email_verified': 'البريد متأكد',
    'score': 'النقاط',
    'user': 'الطالب',
    'package': 'الباقة',
    'price': 'السعر',
    'original_price': 'السعر قبل الخصم',
    'discount_percentage': 'نسبة الخصم',
    'is_trial': 'تجريبية',
    'period_days': 'المدة (أيام)',
    'number_of_questions': 'عدد الأسئلة',
    'description': 'الوصف',
    'start_date': 'من',
    'end_date': 'إلى',
    'subscription_status': 'حالة الاشتراك',
    'code': 'الكود',
    'marketer': 'المسوّق',
    'type': 'النوع',
    'value': 'القيمة',
    'used_count': 'مرات الاستخدام',
    'quantity': 'العدد المسموح',
    'from_date': 'من تاريخ',
    'to_date': 'إلى تاريخ',
    'amount': 'المبلغ',
    'currency': 'العملة',
    'is_success': 'ناجحة',
    'invoice_number': 'رقم الفاتورة',
    'total_amount': 'الإجمالي',
    'sent_to_accounting': 'اتبعتت للمحاسبة',
    'created_at': 'تاريخ الإضافة',
    'updated_at': 'آخر تعديل',
    'rating': 'التقييم',
    'mobile': 'الموبايل',
    'message': 'الرسالة',
    'key': 'المفتاح',
    'is_default': 'افتراضي',
    'specialization': 'التخصص',
    'governorate': 'المحافظة',
    'profile_completed': 'الملف مكتمل',
    'mode': 'النوع',
    'groups': 'الصلاحيات (الدور)',
}


def field_label(model, name):
    if name in FIELD_LABELS:
        return FIELD_LABELS[name]
    try:
        return to_arabic(str(model._meta.get_field(name).verbose_name))
    except Exception:
        return to_arabic(name.replace('_', ' '))


def plain(value, limit=None):
    """HTML -> one line of plain text."""
    text = re.sub(r'\s+', ' ', strip_tags(str(value or '')).replace('&nbsp;', ' ')).strip()
    text = text.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&quot;', '"')
    if limit and len(text) > limit:
        return text[:limit - 1].rstrip() + '…'
    return text


def raw_value(obj, name):
    """The value as stored (choices as their label, relations as the related object)."""
    display = getattr(obj, f'get_{name}_display', None)
    if callable(display):
        return to_arabic(display())
    value = getattr(obj, name, None)
    return value() if callable(value) else value


def text_value(obj, name):
    """A value as plain text, for export and for table cells."""
    value = raw_value(obj, name)
    if value is None or value == '':
        return ''
    if isinstance(value, bool):
        return 'نعم' if value else 'لا'
    if isinstance(value, datetime):
        return timezone.localtime(value).strftime('%Y-%m-%d %H:%M') if timezone.is_aware(value) else value.strftime('%Y-%m-%d %H:%M')
    if isinstance(value, date):
        return value.strftime('%Y-%m-%d')
    if hasattr(value, 'all') and callable(value.all):  # many-to-many
        return '، '.join(str(v) for v in value.all())
    return plain(value)
