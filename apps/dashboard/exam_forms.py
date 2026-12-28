import re

from django import forms
from django.forms import BaseInlineFormSet, inlineformset_factory
from django.utils.html import escape

from apps.content.models import Category
from apps.dashboard.forms import BaseDashboardForm
from apps.dashboard.labels import FIELD_LABELS, plain
from apps.exams.models import Answer, ExamTrialDetail, Question

# Formatting that would be lost if the text were edited as plain text: such text is edited as HTML.
RICH = re.compile(r'<\s*(b|strong|i|em|u|sub|sup|table|img|ul|ol|li|a|h\d)\b', re.I)


def multiline_plain(html):
    # Paragraphs and line breaks become new lines; everything else is plain text.
    text = re.sub(r'(?i)</p\s*>|<br\s*/?>|</div\s*>', '\n', str(html or ''))
    lines = [plain(line) for line in text.split('\n')]
    return '\n'.join(line for line in lines if line)


def is_rich(html):
    return bool(html and RICH.search(html))


def to_html(text, old_html=None):
    """Plain text from the form -> the stored HTML; unchanged text keeps its old HTML."""
    text = (text or '').strip()
    if old_html is not None and plain(old_html, None) == plain(text, None):
        return old_html
    if not text:
        return None
    return ''.join(f'<p>{escape(line)}</p>' for line in text.splitlines() if line.strip())


class PlainTextMixin:
    """Edit stored HTML fields as plain text, unless they hold real formatting."""

    plain_fields = ()

    def _setup_plain(self):
        self.rich = set()
        for name in self.plain_fields:
            if name not in self.fields:
                continue
            old = getattr(self.instance, name, None) if self.instance and self.instance.pk else None
            if is_rich(old):
                self.rich.add(name)
                self.fields[name].help_text = 'النص ده فيه تنسيق (عريض، أس، جدول...)، فبيتعدّل كـ HTML.'
            elif old:
                self.initial[name] = multiline_plain(old)

    def _clean_plain(self, cleaned):
        for name in self.plain_fields:
            if name in cleaned and name not in self.rich:
                old = getattr(self.instance, name, None) if self.instance and self.instance.pk else None
                cleaned[name] = to_html(cleaned[name], old)
        return cleaned


class QuestionForm(PlainTextMixin, BaseDashboardForm):
    """The whole question on one page: text, picture, classification, options and status."""

    plain_fields = ('text_question', 'notes', 'hint')

    class Meta:
        model = Question
        fields = [
            'text_question', 'question_image', 'notes',
            'category', 'sub_category', 'sub_subcategory', 'difficulty',
            'status', 'needs_review', 'review_note', 'keep_answer_order',
            'hint', 'show_answer_explanation', 'show_hint', 'video_link', 'show_video', 'time_minutes',
        ]
        widgets = {
            'text_question': forms.Textarea(attrs={'dir': 'auto', 'rows': 5, 'placeholder': 'اكتب السؤال هنا...'}),
            'notes': forms.Textarea(attrs={'dir': 'auto', 'rows': 4, 'placeholder': 'ليه الإجابة دي صح؟ (اختياري)'}),
            'hint': forms.Textarea(attrs={'dir': 'auto', 'rows': 2}),
            'review_note': forms.Textarea(attrs={'dir': 'auto', 'rows': 2}),
            'question_image': forms.URLInput(attrs={'placeholder': 'https://...', 'dir': 'ltr'}),
            'video_link': forms.URLInput(attrs={'placeholder': 'https://...', 'dir': 'ltr'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name in FIELD_LABELS:
                field.label = FIELD_LABELS[name]
        self.fields['text_question'].required = True
        self.fields['text_question'].error_messages['required'] = 'اكتب السؤال.'
        self.fields['category'].queryset = Category.objects.filter(level=1).order_by('order', 'name')
        self.fields['sub_category'].queryset = Category.objects.filter(level=2).order_by('order', 'name')
        self.fields['sub_subcategory'].queryset = Category.objects.filter(level=3).order_by('order', 'name')
        self.fields['category'].empty_label = 'اختار الامتحان'
        self.fields['sub_category'].empty_label = 'اختار التخصص'
        self.fields['sub_subcategory'].empty_label = 'اختار المادة'
        self.fields['difficulty'].choices = [('', 'غير محدد'), (1, 'سهل'), (2, 'متوسط'), (3, 'صعب')]
        self.fields['status'].choices = [(Question.ACTIVE, 'نشط (يظهر للطلاب)'), (Question.INACTIVE, 'موقوف')]
        self._setup_plain()

    def clean(self):
        cleaned = self._clean_plain(super().clean())
        exam, spec, subj = cleaned.get('category'), cleaned.get('sub_category'), cleaned.get('sub_subcategory')
        # Fill the parents from the lowest level chosen, and refuse a mismatched chain.
        if subj and not spec:
            spec = cleaned['sub_category'] = subj.parent
        if spec and not exam:
            exam = cleaned['category'] = spec.parent
        if subj and spec and subj.parent_id != spec.pk:
            self.add_error('sub_subcategory', 'المادة دي مش تحت التخصص اللي اخترته.')
        if spec and exam and spec.parent_id != exam.pk:
            self.add_error('sub_category', 'التخصص ده مش تحت الامتحان اللي اخترته.')
        return cleaned


class AnswerForm(PlainTextMixin, BaseDashboardForm):
    plain_fields = ('answer_option',)

    class Meta:
        model = Answer
        fields = ['answer_option']
        widgets = {'answer_option': forms.Textarea(attrs={'rows': 1})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['answer_option'].label = 'الاختيار'
        self._setup_plain()

    def clean(self):
        return self._clean_plain(super().clean())


class BaseAnswerFormSet(BaseInlineFormSet):
    """Options + the chosen correct one (radio named "correct", value = row index)."""

    def __init__(self, *args, correct=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.correct = correct
        self.correct_form = None

    def filled(self):
        return [f for f in self.forms
                if f.cleaned_data and not f.cleaned_data.get('DELETE') and f.cleaned_data.get('answer_option')]

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        filled = self.filled()
        if len(filled) < 2:
            raise forms.ValidationError('لازم اختيارين على الأقل.')
        try:
            chosen = self.forms[int(self.correct)]
        except (TypeError, ValueError, IndexError):
            chosen = None
        if chosen not in filled:
            raise forms.ValidationError('علّم الإجابة الصحيحة (الدايرة اللي جنب الاختيار).')
        self.correct_form = chosen
        removed = [f.instance for f in self.forms
                   if f.instance.pk and f not in filled]
        if removed and ExamTrialDetail.objects.filter(answer__in=removed).exists():
            raise forms.ValidationError('مينفعش تمسح اختيار طلاب جاوبوه قبل كده. عدّل نصه بدل ما تمسحه.')

    def save(self, commit=True):
        # An emptied option counts as deleted.
        for form in self.forms:
            if form.instance.pk and form.cleaned_data and not form.cleaned_data.get('answer_option'):
                form.cleaned_data['DELETE'] = True
        self.__dict__.pop('_deleted_form_indexes', None)  # Django caches the list during validation
        return super().save(commit)


AnswerFormSet = inlineformset_factory(
    Question, Answer, form=AnswerForm, formset=BaseAnswerFormSet,
    fields=['answer_option'], extra=0, can_delete=True,
)

LETTERS = 'ABCDEF'


def answer_formset(data=None, instance=None):
    """Options formset with enough empty rows to reach 4 (and up to 6)."""
    existing = instance.answers.filter(deleted_at__isnull=True).count() if instance and instance.pk else 0
    formset_class = inlineformset_factory(
        Question, Answer, form=AnswerForm, formset=BaseAnswerFormSet,
        fields=['answer_option'], extra=max(0, len(LETTERS) - existing),
        max_num=len(LETTERS), can_delete=True,
    )
    queryset = Answer.objects.filter(deleted_at__isnull=True).order_by('id')
    correct = data.get('correct') if data is not None else None
    formset = formset_class(data, instance=instance or Question(), prefix='answers', queryset=queryset, correct=correct)
    if data is None and instance and instance.pk:
        for i, form in enumerate(formset.forms):
            if form.instance.pk and form.instance.pk == instance.correct_answer_id:
                formset.correct = str(i)
    return formset
