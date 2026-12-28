"""Excel / CSV export and import for the dashboard.

Export writes what the list shows (search and filters applied). Import reads a file, checks every row,
shows a preview, and only writes after the user confirms. A row with a "الرقم" (id) updates that record,
a row without it creates a new one.
"""
import csv
import io
import os
import re
import uuid

from django.conf import settings
from django.db import transaction
from django.forms import modelform_factory
from django.http import HttpResponse
from django.utils.html import escape

from apps.dashboard.labels import field_label, plain, text_value

MAX_EXPORT = 50000
MAX_IMPORT = 20000
TMP_DIR = os.path.join(settings.MEDIA_ROOT, 'import_tmp')

TRUE_WORDS = {'1', 'true', 'yes', 'y', 'نعم', 'صح', 'اه', 'أه', 'ايوه', 'مفعل', 'active', 'نشط', '✓'}
FALSE_WORDS = {'0', 'false', 'no', 'n', 'لا', 'غلط', 'مش مفعل', 'inactive', 'غير نشط', ''}


# --------------------------------------------------------------------------- files

def write_xlsx(headers, rows, sheet='البيانات', notes=None):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet[:31]
    ws.sheet_view.rightToLeft = True
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='1D4ED8')
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    for row in rows:
        ws.append([_safe_cell(v) for v in row])
    for i, h in enumerate(headers, 1):
        width = 60 if h in ('السؤال', 'الشرح') else 28 if h.startswith('اختيار') else max(12, min(40, len(str(h)) + 6))
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = 'A2'
    if notes:
        info = wb.create_sheet('طريقة الاستخدام')
        info.sheet_view.rightToLeft = True
        info.column_dimensions['A'].width = 110
        for line in notes:
            info.append([line])
            info.cell(info.max_row, 1).alignment = Alignment(wrap_text=True, vertical='top')
        info['A1'].font = Font(bold=True, size=13)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _safe_cell(value):
    # Excel formula injection: a cell that starts with = + - @ is shown as text.
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@') and not re.fullmatch(r'[-+]?\d+(\.\d+)?', value):
        return "'" + value
    return value


def file_response(content, filename, kind):
    if kind == 'csv':
        response = HttpResponse(content, content_type='text/csv; charset=utf-8')
    else:
        response = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def write_csv(headers, rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_safe_cell(v) for v in row])
    return '\ufeff' + buf.getvalue()  # BOM so Excel opens Arabic correctly


def read_rows(path):
    """Rows of an uploaded .xlsx or .csv as dicts keyed by the header text."""
    if path.lower().endswith('.csv'):
        with open(path, encoding='utf-8-sig', newline='') as f:
            reader = csv.reader(f)
            data = list(reader)
    else:
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        data = [['' if v is None else v for v in row] for row in ws.iter_rows(values_only=True)]
        wb.close()
    if not data:
        return [], []
    headers = [str(h or '').strip() for h in data[0]]
    rows = []
    for values in data[1:]:
        if not any(str(v).strip() for v in values):
            continue
        rows.append({h: (str(v).strip() if not isinstance(v, (int, float)) else v)
                     for h, v in zip(headers, list(values) + [''] * (len(headers) - len(values))) if h})
    return headers, rows


def save_upload(upload):
    os.makedirs(TMP_DIR, exist_ok=True)
    ext = '.csv' if upload.name.lower().endswith('.csv') else '.xlsx'
    token = uuid.uuid4().hex
    path = os.path.join(TMP_DIR, token + ext)
    with open(path, 'wb') as f:
        for chunk in upload.chunks():
            f.write(chunk)
    return token, path


def upload_path(token):
    if not re.fullmatch(r'[0-9a-f]{32}', token or ''):
        return None
    for ext in ('.xlsx', '.csv'):
        path = os.path.join(TMP_DIR, token + ext)
        if os.path.exists(path):
            return path
    return None


def as_bool(value):
    text = str(value).strip().lower()
    if text in TRUE_WORDS:
        return True
    if text in FALSE_WORDS:
        return False
    raise ValueError('اكتب نعم أو لا')


# --------------------------------------------------------------------------- generic models

class ModelTable:
    """Export/import for any registered section, driven by the model's own fields."""

    def __init__(self, model, config):
        self.model = model
        self.config = config
        self.exclude = set(config.get('exclude', ['created_at', 'updated_at', 'deleted_at'])) | {'password'}

    # columns
    def export_fields(self):
        names = ['id']
        for f in self.model._meta.fields:
            if f.name == 'id' or f.name in ('password', 'otp', 'deleted_at'):
                continue
            names.append(f.name)
        return names

    def import_fields(self):
        names = []
        for f in self.model._meta.fields:
            if f.auto_created or not f.editable or f.name in self.exclude or f.name == 'id':
                continue
            names.append(f.name)
        return names

    def headers(self, names):
        return [field_label(self.model, n) for n in names]

    # export
    def export(self, queryset, kind):
        names = self.export_fields()
        related = [f.name for f in self.model._meta.fields if f.is_relation and f.name in names]
        rows = ([text_value(obj, n) if n != 'id' else obj.pk for n in names]
                for obj in queryset.select_related(*related)[:MAX_EXPORT])
        headers = self.headers(names)
        return write_csv(headers, rows) if kind == 'csv' else write_xlsx(headers, rows)

    def template(self):
        names = ['id'] + self.import_fields()
        notes = [
            'طريقة الاستيراد',
            '• أول صف هو أسماء الأعمدة: متغيّرهاش. ممكن تشيل أي عمود مش محتاجه.',
            '• عمود "الرقم": سيبه فاضي عشان تضيف سجل جديد، أو اكتب رقم سجل موجود عشان تعدّله.',
            '• الخانات اللي جوابها نعم/لا: اكتب نعم أو لا.',
            '• الخانات اللي بتختار من قائمة (زي الحالة): اكتب الاسم زي ما بيظهر في اللوحة، أو رقمه.',
            '• الخانات اللي بتتبع سجل تاني (زي القسم): اكتب رقمه أو اسمه بالظبط.',
            '• قبل الحفظ هتشوف معاينة بكل صف وأخطاءه، ومفيش حاجة بتتحفظ غير لما توافق.',
        ]
        return write_xlsx(self.headers(names), [], notes=notes)

    # import
    def _field_by_header(self, headers):
        lookup = {}
        for name in ['id'] + self.import_fields():
            lookup[field_label(self.model, name).strip().lower()] = name
            lookup[name.lower()] = name
        return {h: lookup.get(h.strip().lower()) for h in headers}

    def _convert(self, field, value):
        if value in ('', None):
            return ''
        if field.is_relation:
            target = field.related_model
            if str(value).strip().isdigit():
                return str(int(float(value)))
            for attr in ('name', 'title', 'code', 'phone'):
                if any(f.name == attr for f in target._meta.fields):
                    match = target.objects.filter(**{f'{attr}__iexact': str(value).strip()}).values_list('pk', flat=True)[:2]
                    if len(match) == 1:
                        return str(match[0])
                    if len(match) > 1:
                        raise ValueError(f'"{value}" موجود أكتر من مرة، اكتب رقمه بدل اسمه')
            raise ValueError(f'مش لاقي "{value}"')
        if field.choices:
            text = str(value).strip()
            for key, label in field.flatchoices:
                if text in (str(key), str(label)) or text == str(_ar(label)):
                    return str(key)
            if text.replace('.0', '').isdigit():
                return text.replace('.0', '')
            raise ValueError(f'"{value}" مش من الاختيارات المسموحة')
        if field.get_internal_type() == 'BooleanField':
            return 'on' if as_bool(value) else ''
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)

    def check(self, rows, headers):
        """[(row number, action, label, errors, form or None)] without saving anything."""
        mapping = self._field_by_header(headers)
        names = [n for n in mapping.values() if n and n != 'id']
        if not names:
            return None, 'أسماء الأعمدة مش مطابقة. نزّل النموذج واستخدمه.'
        form_class = modelform_factory(self.model, fields=names)
        results = []
        for number, row in enumerate(rows[:MAX_IMPORT], start=2):
            errors = []
            data = {}
            pk = None
            for header, name in mapping.items():
                if not name:
                    continue
                value = row.get(header, '')
                if name == 'id':
                    if str(value).strip():
                        pk = str(value).strip().replace('.0', '')
                    continue
                try:
                    data[name] = self._convert(self.model._meta.get_field(name), value)
                except ValueError as e:
                    errors.append(f'{field_label(self.model, name)}: {e}')
            instance = None
            if pk:
                instance = self.model.objects.filter(pk=pk).first()
                if not instance:
                    errors.append(f'مفيش سجل رقمه {pk}')
            if instance is not None:
                # Columns left out of the file keep their current values.
                current = modelform_factory(self.model, fields=names)(instance=instance).initial
                for name in names:
                    if name not in data:
                        data[name] = current.get(name)
            form = form_class(data=data, instance=instance) if not errors else None
            if form is not None and not form.is_valid():
                for name, errs in form.errors.items():
                    errors.append(f'{field_label(self.model, name) if name != "__all__" else "الصف"}: {" ".join(errs)}')
                form = None
            label = plain(str(instance) if instance else next((v for v in row.values() if str(v).strip()), ''), 70)
            results.append((number, 'update' if pk else 'create', label, errors, form))
        return results, None

    def apply(self, results):
        with transaction.atomic():
            for _, _, _, errors, form in results:
                if form is not None and not errors:
                    form.save()


def _ar(label):
    from apps.dashboard.arabic import to_arabic
    return to_arabic(label)


# --------------------------------------------------------------------------- questions

LETTERS = 'ABCDEF'
DIFFICULTY_WORDS = {'سهل': 1, 'easy': 1, '1': 1, 'متوسط': 2, 'medium': 2, '2': 2, 'صعب': 3, 'hard': 3, '3': 3}


class QuestionTable:
    """Questions as one row each: text, options A-F, the correct letter, explanation and classification."""

    HEADERS = (['الرقم', 'السؤال'] + [f'اختيار {l}' for l in LETTERS] +
               ['الإجابة الصحيحة', 'الشرح', 'الامتحان', 'التخصص', 'المادة', 'الصعوبة', 'الحالة', 'يحتاج مراجعة', 'ملاحظة المراجعة'])

    def __init__(self):
        from apps.exams.models import Question
        self.model = Question

    def _row(self, q):
        answers = sorted([a for a in q.answers.all() if a.deleted_at is None], key=lambda a: a.id)
        opts = [plain(a.answer_option) for a in answers][:len(LETTERS)]
        ids = [a.id for a in answers]
        key = LETTERS[ids.index(q.correct_answer_id)] if q.correct_answer_id in ids[:len(LETTERS)] else ''
        return ([q.pk, plain(q.text_question)] + opts + [''] * (len(LETTERS) - len(opts)) + [
            key, plain(q.notes),
            q.category.name if q.category else '', q.sub_category.name if q.sub_category else '',
            q.sub_subcategory.name if q.sub_subcategory else '',
            {1: 'سهل', 2: 'متوسط', 3: 'صعب'}.get(q.difficulty, ''),
            'نشط' if q.status == 1 else 'موقوف', 'نعم' if q.needs_review else 'لا', q.review_note or '',
        ])

    def export(self, queryset, kind):
        qs = queryset.select_related('category', 'sub_category', 'sub_subcategory').prefetch_related('answers')[:MAX_EXPORT]
        rows = (self._row(q) for q in qs)
        return write_csv(self.HEADERS, rows) if kind == 'csv' else write_xlsx(self.HEADERS, rows, sheet='الأسئلة')

    def template(self):
        example = ['', 'A 45-year-old woman presents with symmetric swelling of the MCP and PIP joints. What is the most likely diagnosis?',
                   'Rheumatoid arthritis', 'Osteoarthritis', 'Gout', 'Psoriatic arthritis', '', '', 'A',
                   'Symmetric small-joint arthritis with morning stiffness is typical of RA.',
                   'Residency Entrance - Medicine', 'Royal Medical Services (RMS)', 'Internal Medicine', 'متوسط', 'نشط', 'لا', '']
        notes = [
            'طريقة إدخال الأسئلة',
            '• كل صف = سؤال. الصف التاني في الشيت مثال: امسحه أو اكتب فوقه.',
            '• "الرقم": فاضي = سؤال جديد. رقم سؤال موجود = تعديله (الأعمدة اللي تمسحها من الملف بتفضل زي ما هي).',
            '• الاختيارات من A لحد F: لازم اختيارين على الأقل. سيب الباقي فاضي.',
            '• "الإجابة الصحيحة": حرف واحد من الاختيارات اللي كتبتها (A أو B أو ...).',
            '• "الامتحان" و"التخصص" و"المادة": الاسم بالظبط زي ما هو في التصنيفات، أو رقمه. كفاية تكتب المادة لو اسمها مش متكرر.',
            '• "الصعوبة": سهل أو متوسط أو صعب.  "الحالة": نشط أو موقوف.  "يحتاج مراجعة": نعم أو لا.',
            '• قبل الحفظ هتشوف معاينة بكل صف وأخطاءه، ومفيش حاجة بتتحفظ غير لما توافق.',
        ]
        return write_xlsx(self.HEADERS, [example], sheet='الأسئلة', notes=notes)

    def _category(self, value, level, parent=None):
        from apps.content.models import Category
        text = str(value or '').strip()
        if not text:
            return None
        if text.replace('.0', '').isdigit():
            cat = Category.objects.filter(pk=int(float(text)), level=level).first()
            if not cat:
                raise ValueError(f'مفيش تصنيف رقمه {text} في المستوى ده')
            return cat
        qs = Category.objects.filter(level=level, name__iexact=text)
        if parent is not None:
            qs = qs.filter(parent=parent)
        found = list(qs[:2])
        if not found:
            raise ValueError(f'مش لاقي "{text}"' + (f' تحت "{parent.name}"' if parent else ''))
        if len(found) > 1:
            raise ValueError(f'"{text}" متكرر، اكتب الامتحان والتخصص كمان أو اكتب رقمه')
        return found[0]

    def check(self, rows, headers):
        if 'السؤال' not in headers:
            return None, 'الملف لازم يبقى فيه عمود "السؤال". نزّل النموذج واستخدمه.'
        Question = self.model
        results = []
        for number, row in enumerate(rows[:MAX_IMPORT], start=2):
            errors = []
            plan = {'row': row}
            pk = str(row.get('الرقم', '')).strip().replace('.0', '')
            q = None
            if pk:
                q = Question.objects.filter(pk=pk).prefetch_related('answers').first()
                if not q:
                    errors.append(f'مفيش سؤال رقمه {pk}')
            text = str(row.get('السؤال', '')).strip()
            if not text and not q:
                errors.append('السؤال فاضي')
            opts_given = any(f'اختيار {l}' in headers for l in LETTERS)
            opts = [str(row.get(f'اختيار {l}', '')).strip() for l in LETTERS]
            while opts and not opts[-1]:
                opts.pop()
            if opts_given and (q is None or any(opts)):
                if '' in opts:
                    errors.append(f'فيه اختيار فاضي في النص ({LETTERS[opts.index("")]})')
                if len([o for o in opts if o]) < 2:
                    errors.append('لازم اختيارين على الأقل')
            elif q is None:
                errors.append('مفيش اختيارات')
            key = str(row.get('الإجابة الصحيحة', '')).strip().upper()
            changes_options = opts_given and any(opts)
            if key or q is None or changes_options:
                count = len(opts) if changes_options else len([a for a in q.answers.all() if a.deleted_at is None]) if q else 0
                if not key or key not in LETTERS[:count]:
                    errors.append('الإجابة الصحيحة لازم تبقى حرف من الاختيارات (A, B, ...)')
            try:
                exam = self._category(row.get('الامتحان'), 1)
                spec = self._category(row.get('التخصص'), 2, exam)
                subj = self._category(row.get('المادة'), 3, spec)
                if subj and not spec:
                    spec = subj.parent
                if spec and not exam:
                    exam = spec.parent
                plan.update(exam=exam, spec=spec, subj=subj)
            except ValueError as e:
                errors.append(f'التصنيف: {e}')
            diff = str(row.get('الصعوبة', '')).strip().lower().replace('.0', '')
            if diff and diff not in DIFFICULTY_WORDS:
                errors.append('الصعوبة: اكتب سهل أو متوسط أو صعب')
            for col in ('الحالة', 'يحتاج مراجعة'):
                if str(row.get(col, '')).strip():
                    try:
                        as_bool(row[col])
                    except ValueError:
                        errors.append(f'{col}: اكتب {"نشط أو موقوف" if col == "الحالة" else "نعم أو لا"}')
            if q is not None and opts_given and any(opts):
                from apps.exams.models import ExamTrialDetail
                current = sorted([a for a in q.answers.all() if a.deleted_at is None], key=lambda a: a.id)
                extra = current[len(opts):]
                if extra and ExamTrialDetail.objects.filter(answer__in=extra).exists():
                    errors.append('مينفعش تقلل عدد الاختيارات: طلاب اختاروا الاختيار اللي هيتشال')
            plan.update(q=q, text=text, opts=opts if opts_given else None, key=key, diff=diff, headers=headers)
            label = plain(text or (q.text_question if q else ''), 80)
            results.append((number, 'update' if q else 'create', label, errors, plan))
        return results, None

    @staticmethod
    def _html(text, old_html=None):
        # Keep the stored formatting when the plain text did not change.
        if old_html is not None and plain(old_html) == plain(text):
            return old_html
        return ''.join(f'<p>{escape(line)}</p>' for line in str(text).splitlines() if line.strip()) or ''

    def apply(self, results):
        from apps.exams.models import Answer, Question
        with transaction.atomic():
            for _, _, _, errors, plan in results:
                if errors:
                    continue
                q, headers, row = plan['q'], plan['headers'], plan['row']
                if q is None:
                    q = Question(status=Question.ACTIVE, question_type=Question.QUESTION_TYPE_QUESTION,
                                 answer_type=Question.ANSWER_TYPE_RADIO)
                if plan['text']:
                    q.text_question = self._html(plan['text'], q.text_question if q.pk else None)
                if 'الشرح' in headers:
                    q.notes = self._html(row.get('الشرح', ''), q.notes if q.pk else None)
                if any(h in headers for h in ('الامتحان', 'التخصص', 'المادة')):
                    q.category, q.sub_category, q.sub_subcategory = plan['exam'], plan['spec'], plan['subj']
                if plan['diff']:
                    q.difficulty = DIFFICULTY_WORDS[plan['diff']]
                if str(row.get('الحالة', '')).strip():
                    q.status = Question.ACTIVE if as_bool(row['الحالة']) else Question.INACTIVE
                if str(row.get('يحتاج مراجعة', '')).strip():
                    q.needs_review = as_bool(row['يحتاج مراجعة'])
                if 'ملاحظة المراجعة' in headers:
                    q.review_note = str(row.get('ملاحظة المراجعة', '')).strip() or None
                q.save()
                if plan['opts']:
                    current = sorted([a for a in q.answers.all() if a.deleted_at is None], key=lambda a: a.id) if q.pk else []
                    kept = []
                    for i, text in enumerate(plan['opts']):
                        if i < len(current):
                            a = current[i]
                            new_html = self._html(text, a.answer_option)
                            if new_html != a.answer_option:
                                a.answer_option = new_html
                                a.save(update_fields=['answer_option', 'updated_at'])
                        else:
                            a = Answer.objects.create(question=q, answer_option=self._html(text))
                        kept.append(a)
                    for a in current[len(plan['opts']):]:
                        a.delete()
                    if plan['key']:
                        q.correct_answer = kept[LETTERS.index(plan['key'])]
                        q.save(update_fields=['correct_answer'])
                elif plan['key']:
                    current = sorted([a for a in q.answers.all() if a.deleted_at is None], key=lambda a: a.id)
                    if LETTERS.index(plan['key']) < len(current):
                        q.correct_answer = current[LETTERS.index(plan['key'])]
                        q.save(update_fields=['correct_answer'])


def table_for(section, model, config):
    return QuestionTable() if section == 'questions' else ModelTable(model, config)
